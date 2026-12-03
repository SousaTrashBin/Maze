"""Energy pillar: per-operation static work deltas and optional calibrated impact estimates.

Without a calibration profile, findings report exact per-request structural work deltas
(requests received, data accesses and executed statements per service) and flag loop-amplified
growth. With a Schema v1 calibration profile, deltas are additionally weighted by observed
workload traffic, separated into app vs database costs, and checked against noise bands.
"""

from __future__ import annotations

from orchestrator.core.analysis.base_validator import BaseValidator
from orchestrator.core.analysis.checks import EnergyCheckId
from orchestrator.core.application import ApplicationModel
from orchestrator.core.communication.operation_flow import FlowFacts
from orchestrator.core.energy.calibration import (
    CalibrationProfile,
    EnergyAssessment,
    assess_energy_deltas,
    check_profile_compatibility,
    demand_deltas,
    max_loop_degree,
)
from orchestrator.core.energy.endpoints import energy_endpoints
from orchestrator.core.energy.profile import (
    Demand,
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


def _evaluate_deltas(
    model: ApplicationModel,
    calibration: CalibrationProfile | None = None,
    calibration_error: str | None = None,
) -> tuple[
    ValidationResult,
    EnergyAssessment | None,
    str | None,
    tuple[tuple[str, str, str], ...],
]:
    """Compare baseline and candidate operation work and optionally assess calibrated impact."""
    if model.baseline_flow is None:
        return (
            ValidationResult(
                validator_name="Operation work deltas",
                check_id=EnergyCheckId.OPERATION_DELTAS,
                skipped_reason="No baseline flow facts; work deltas need a baseline revision.",
            ),
            None,
            calibration_error,
            (),
        )
    flows = (model.baseline_flow, candidate_flow(model))
    before, after = (operation_profiles(flow) for flow in flows)
    route_inventory = tuple(sorted(before.keys() | after.keys()))
    fallback_reason = calibration_error
    assessment: EnergyAssessment | None = None
    if calibration is not None and fallback_reason is None:
        try:
            fallback_reason = check_profile_compatibility(
                before, after, tuple(s.name for s in model.services), calibration
            )
            if fallback_reason is None:
                assessment = assess_energy_deltas(before, after, calibration)
        except ValueError as exc:
            fallback_reason = f"Calibration profile could not be applied: {exc}"
    violations = []
    # Unprofiled services become coverage gaps only when a traced call reaches them.
    coverage: dict = {}
    unprofiled = sorted({i.file for flow in flows for i in unprofiled_services(flow)})
    for entry in sorted(before.keys() & after.keys()):
        old, new = before[entry], after[entry]
        coverage.update(dict.fromkeys((*old.coverage, *new.coverage)))
        for service in sorted(old.demand.keys() | new.demand.keys()):
            deltas = demand_deltas(
                old.demand.get(service, Demand()), new.demand.get(service, Demand())
            )
            if not deltas:
                continue
            any_rises = any(rises(d) for d in deltas.values())
            loop_amplified = any(rises(d) and max_loop_degree(d) >= 1 for d in deltas.values())
            if not any_rises:
                severity = Severity.INFO
            elif assessment is not None:
                status, calibrated = assessment.key_statuses.get(
                    (*entry, service), ("uncalibrated", "medium")
                )
                severity = (
                    Severity.INFO
                    if not loop_amplified
                    and (
                        status == "within_noise"
                        or (assessment.suppression_allowed and calibrated == "info")
                    )
                    else Severity.WARNING
                )
            else:
                severity = Severity.WARNING
            operation = f"{entry[1]} {entry[2]}"
            summary = "; ".join(f"{name} {render(delta)}" for name, delta in deltas.items())
            issue = f"{operation} ({entry[0]}) changes {service} work per request: {summary}."
            if loop_amplified:
                issue += " [loop-amplified]"
            violations.append(
                Violation(
                    severity=severity,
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
    if fallback_reason is not None:
        notes.append(f"WARNING: {fallback_reason}")
    elif assessment is not None:
        notes.append(
            f"Calibrated using {assessment.metric_basis} profile "
            f"(revision {assessment.profile_revision}, n={assessment.n:g}, "
            f"n_range={assessment.n_range[0]:g}..{assessment.n_range[1]:g})."
        )
        if assessment.stale:
            notes.append(
                f"WARNING: Calibration profile is {assessment.age_days:.1f} days old "
                f"(exceeds max_age_days={assessment.max_age_days}); rerun weekly calibration."
            )
        if assessment.recalibration_needed:
            notes.append("WARNING: Week-over-week drift check flagged recalibration_needed.")
        if not assessment.held_out_validated:
            notes.append(
                "WARNING: Calibration profile lacks passed held-out revision validation; "
                "rising work findings are kept at WARNING."
            )
        elif not assessment.suppression_allowed:
            notes.append(
                "WARNING: Noise-band warning suppression disabled "
                "(stale or recalibration-flagged profile)."
            )
        if assessment.drift_reason:
            notes.append(f"Drift detail ({assessment.drift_status}): {assessment.drift_reason}")
        notes.append(
            "Confidence status across changed endpoints: "
            f"{assessment.status_counts['calibrated']} calibrated, "
            f"{assessment.status_counts['within_noise']} within noise, "
            f"{assessment.status_counts['uncalibrated']} uncalibrated, "
            f"{assessment.status_counts['incomplete']} incomplete, "
            f"{assessment.status_counts['unassessed']} unassessed."
        )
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
    return (
        ValidationResult(
            validator_name="Operation work deltas",
            check_id=EnergyCheckId.OPERATION_DELTAS,
            violations=tuple(violations),
            notes=tuple(notes),
            coverage=tuple(coverage),
        ),
        assessment,
        fallback_reason,
        route_inventory,
    )


def analyze_deltas(
    model: ApplicationModel,
    calibration: CalibrationProfile | None = None,
    calibration_error: str | None = None,
) -> tuple[ValidationResult, EnergyAssessment | None]:
    """Compare baseline and candidate operation work and optionally assess calibrated impact."""
    result, assessment, _, _ = _evaluate_deltas(model, calibration, calibration_error)
    return result, assessment


class OperationDeltaValidator(BaseValidator):
    check_id = EnergyCheckId.OPERATION_DELTAS

    def __init__(
        self,
        calibration: CalibrationProfile | None = None,
        calibration_error: str | None = None,
    ) -> None:
        self.calibration = calibration
        self.calibration_error = calibration_error
        self.last_assessment: EnergyAssessment | None = None
        self.last_fallback_reason: str | None = None
        self.last_route_inventory: tuple[tuple[str, str, str], ...] = ()

    @property
    def name(self) -> str:
        return "Operation work deltas"

    @property
    def description(self) -> str:
        return "Compares per-service work of each entry endpoint between baseline and candidate."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        result, assessment, fallback_reason, route_inventory = _evaluate_deltas(
            model, self.calibration, self.calibration_error
        )
        self.last_assessment = assessment
        self.last_fallback_reason = fallback_reason
        self.last_route_inventory = route_inventory
        return result
