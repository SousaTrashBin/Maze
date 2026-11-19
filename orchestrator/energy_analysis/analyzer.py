"""Energy pillar, slice 1: per-operation static work deltas between baseline and candidate.

No energy is estimated: findings report how much remote, database and in-service work each
entry endpoint adds or removes per service. Later slices weigh these deltas by measured costs.
"""

from __future__ import annotations

from collections import Counter

from orchestrator.core.analysis.base_validator import BaseValidator
from orchestrator.core.analysis.checks import EnergyCheckId
from orchestrator.core.application import ApplicationModel
from orchestrator.core.communication.operation_flow import FlowFacts
from orchestrator.core.energy.endpoints import energy_endpoints
from orchestrator.core.energy.profile import (
    Demand,
    minus,
    operation_profiles,
    render,
    rises,
    unprofiled_services,
)
from orchestrator.core.energy.remote import remote_calls
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId

NOTE = (
    "Static work counts per request to each entry endpoint: requests received, data accesses "
    "and executed statements per service. n is a loop's unknown iteration count. No energy, "
    "time or joules are estimated; workload mix and runtime costs are not applied."
)


def candidate_flow(model: ApplicationModel) -> FlowFacts:
    # Baseline facts carry no topology calls, so the candidate omits them for a like comparison.
    endpoints = energy_endpoints(
        model.services, model.java, model.provider_endpoints, model.contracts, model.configuration
    )
    remote = remote_calls(model.services, model.java, model.configuration, model.source_files)
    return FlowFacts(model.services, model.java, model.rest, endpoints, remote=remote)


def _deltas(before: Demand, after: Demand) -> dict[str, Counter[int]]:
    deltas = {
        f"requests {label}": minus(
            after.requests.get(label, Counter()), before.requests.get(label, Counter())
        )
        for label in sorted(before.requests.keys() | after.requests.keys())
    }
    deltas["data accesses"] = minus(after.data_accesses, before.data_accesses)
    deltas["statements"] = minus(after.work, before.work)
    return {name: delta for name, delta in deltas.items() if delta}


class OperationDeltaValidator(BaseValidator):
    check_id = EnergyCheckId.OPERATION_DELTAS

    @property
    def name(self) -> str:
        return "Operation work deltas"

    @property
    def description(self) -> str:
        return "Compares per-service work of each entry endpoint between baseline and candidate."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        if model.baseline_flow is None:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="No baseline flow facts; work deltas need a baseline revision.",
            )
        flows = (model.baseline_flow, candidate_flow(model))
        before, after = (operation_profiles(flow) for flow in flows)
        violations = []
        # A service without source endpoints only matters when a profiled call reaches it; the
        # walk records that as an unresolved handler. The rest are counted in a note.
        coverage: dict = {}
        unprofiled = sorted({i.file for flow in flows for i in unprofiled_services(flow)})
        for entry in sorted(before.keys() & after.keys()):
            old, new = before[entry], after[entry]
            coverage.update(dict.fromkeys((*old.coverage, *new.coverage)))
            for service in sorted(old.demand.keys() | new.demand.keys()):
                deltas = _deltas(
                    old.demand.get(service, Demand()), new.demand.get(service, Demand())
                )
                if not deltas:
                    continue
                operation = f"{entry[1]} {entry[2]}"
                summary = "; ".join(f"{name} {render(delta)}" for name, delta in deltas.items())
                issue = f"{operation} ({entry[0]}) changes {service} work per request: {summary}."
                violations.append(
                    Violation(
                        severity=Severity.WARNING
                        if any(rises(d) for d in deltas.values())
                        else Severity.INFO,
                        file=new.file,
                        line_number=new.line,
                        line_content="",
                        issue=issue,
                        rule_id=RuleId.OPERATION_WORK_DELTA,
                        presentation=FindingPresentation(
                            identity=(*entry, service),
                            title=issue,
                            category=RuleId.OPERATION_WORK_DELTA,
                            entities=(
                                ReportEntity("Entry endpoint", f"{entry[0]} {operation}"),
                                ReportEntity("Service", service),
                                *(ReportEntity(n, render(d)) for n, d in deltas.items()),
                            ),
                        ),
                    )
                )
        added = sorted(after.keys() - before.keys())
        removed = sorted(before.keys() - after.keys())
        notes = [NOTE]
        if unprofiled:
            notes.append(
                f"{len(unprofiled)} services have no source endpoints and receive no profiled call: "
                + ", ".join(unprofiled)
                + "."
            )
        if added or removed:
            notes.append(
                f"Entry endpoints without a counterpart: {len(added)} added, {len(removed)} removed; "
                "their work is not compared."
            )
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=tuple(violations),
            notes=tuple(notes),
            coverage=tuple(coverage),
        )
