"""Dependency recovery evidence, distinct from invocation and runtime correctness."""

from dataclasses import asdict, dataclass
from typing import Any

import networkx as nx

from orchestrator.core.application import ApplicationModel
from orchestrator.core.communication.topology import CallOrigin
from orchestrator.core.discovery.deployment import DestinationKind
from orchestrator.core.integrations.code2dfd import FlowKind
from orchestrator.core.results import ValidationResult
from orchestrator.evaluation.static.manifest import (
    ExpectedDependency,
    ExpectedUnresolved,
    LabeledCase,
)
from orchestrator.logical_analysis.graph.cyclic_dependency import cyclic_groups


@dataclass(frozen=True, slots=True)
class DependencyEvidence:
    source: str
    destination: str | None
    file: str
    line: int
    check_id: str
    origin: CallOrigin
    communication: str
    condition: str
    destination_kind: DestinationKind


@dataclass(frozen=True, slots=True)
class RelationshipEvidence:
    source: str | None
    destination: str | None
    kind: str
    file: str | None
    line: int
    destination_kind: str
    imported_as_call: bool
    relationship_id: str
    evidence_id: str | None
    span: tuple[int, int] | None
    origin: str
    metadata_scope: str


@dataclass(frozen=True, slots=True)
class RecoveryCounts:
    matched_edges: int = 0
    extra_edges: int = 0
    missed_edges: int = 0
    matched_unresolved: int = 0
    extra_unresolved: int = 0
    missed_unresolved: int = 0
    unlabeled_cases: int = 0
    incomplete_cases: int = 0

    def __add__(self, other: "RecoveryCounts") -> "RecoveryCounts":
        return RecoveryCounts(
            *(getattr(self, name) + getattr(other, name) for name in self.__dataclass_fields__)
        )


def recovery_counts(
    case: LabeledCase | None,
    edges: tuple[ExpectedDependency, ...],
    unresolved: tuple[ExpectedUnresolved, ...],
    *,
    incomplete: bool = False,
) -> RecoveryCounts:
    if incomplete:
        return RecoveryCounts(incomplete_cases=1)
    if case is None or case.dependencies is None or case.unresolved is None:
        return RecoveryCounts(unlabeled_cases=1)
    expected, observed = set(case.dependencies), set(edges)
    expected_unknown, observed_unknown = set(case.unresolved), set(unresolved)
    return RecoveryCounts(
        len(expected & observed),
        len(observed - expected),
        len(expected - observed),
        len(expected_unknown & observed_unknown),
        len(observed_unknown - expected_unknown),
        len(expected_unknown - observed_unknown),
    )


@dataclass(frozen=True, slots=True)
class CycleEvidence:
    services: tuple[str, ...]
    witness: tuple[ExpectedDependency, ...]


@dataclass(frozen=True, slots=True)
class TopologyEvaluation:
    edges: tuple[ExpectedDependency, ...]
    unresolved: tuple[ExpectedUnresolved, ...]
    evidence: tuple[DependencyEvidence, ...]
    relationships: tuple[RelationshipEvidence, ...]
    cycles: tuple[CycleEvidence, ...]
    counts: RecoveryCounts
    partial: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "edges": [asdict(e) for e in self.edges],
            "unresolved": [asdict(e) for e in self.unresolved],
            "evidence": [asdict(e) for e in self.evidence],
            "relationships": [asdict(e) for e in self.relationships],
            "cycles": [
                {"services": list(c.services), "witness": [asdict(e) for e in c.witness]}
                for c in self.cycles
            ],
            "counts": asdict(self.counts),
            "partial": self.partial,
            "scope": "Possible source-declared dependencies; neither reachability nor executed requests are established. Supplied destination bindings are corroboration, not independent recovery.",
        }


def evaluate_topology(
    model: ApplicationModel, case: LabeledCase | None, result: ValidationResult
) -> TopologyEvaluation:
    """Use captured model facts; no source reads or secondary extraction."""
    binding_status = {(b.source, b.file, b.line): b.destination_kind for b in model.rest.clients}
    flow_status = (
        {
            (f.source, f.destination, location.file, location.line): f.destination_kind
            for f in model.architecture.flows
            for location in f.locations
            if f.kind is FlowKind.HTTP
        }
        if model.architecture
        else {}
    )
    evidence = []
    for call in model.calls:
        file = call.file.as_posix()
        origin = call.origin
        status = (
            DestinationKind.INTERNAL
            if call.destination is not None
            else binding_status.get((call.source, file, call.line), DestinationKind.UNKNOWN)
        )
        if call.check_id == "code2dfd.http":
            status = flow_status.get(
                (call.source, call.destination, file, call.line), DestinationKind.UNKNOWN
            )
        evidence.append(
            DependencyEvidence(
                call.source,
                call.destination,
                file,
                call.line,
                call.check_id,
                origin,
                call.communication.value,
                call.condition.value,
                status,
            )
        )
    edges = tuple(
        sorted(
            {
                ExpectedDependency(e.source, e.destination)
                for e in evidence
                if e.destination is not None
            }
        )
    )
    unresolved = tuple(
        sorted(
            {
                ExpectedUnresolved(e.source, e.file, e.line)
                for e in evidence
                if e.destination is None and e.destination_kind is DestinationKind.UNKNOWN
            }
        )
    )
    imported = {
        (e.source, e.destination, e.file, e.line)
        for e in evidence
        if e.origin is not CallOrigin.NATIVE
    }
    relationships = (
        tuple(
            RelationshipEvidence(
                f.source,
                f.destination,
                f.kind.value,
                location.file if location else None,
                location.line if location else 0,
                f.destination_kind.value,
                f.kind is FlowKind.HTTP
                and location is not None
                and (f.source, f.destination, location.file, location.line) in imported,
                f.relationship_id,
                location.evidence_id if location else None,
                location.span if location else None,
                f.origin.value,
                f.metadata_scope.value,
            )
            for f in model.architecture.flows
            for location in f.locations or (None,)
        )
        if model.architecture
        else ()
    )
    graph: nx.DiGraph = nx.DiGraph()
    graph.add_edges_from((e.source, e.destination) for e in edges)
    identities = {
        v.presentation.identity
        for v in result.violations
        if v.presentation and v.presentation.category == "dependency cycle"
    }
    cycles = tuple(
        CycleEvidence(
            g.services,
            tuple(
                ExpectedDependency(a, b)
                for a, b in zip(g.witness, (*g.witness[1:], g.witness[0]), strict=True)
            ),
        )
        for g in cyclic_groups(graph)
        if g.services in identities
    )
    return TopologyEvaluation(
        edges,
        unresolved,
        tuple(evidence),
        relationships,
        cycles,
        recovery_counts(
            case,
            edges,
            unresolved,
            incomplete=result.failure_reason is not None or result.skipped_reason is not None,
        ),
        bool(model.coverage or result.coverage),
    )
