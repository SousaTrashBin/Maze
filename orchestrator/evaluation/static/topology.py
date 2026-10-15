"""Dependency recovery evidence, distinct from invocation and runtime correctness."""

from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any

import networkx as nx

from orchestrator.core.discovery.deployment import DestinationKind
from orchestrator.core.integrations.code2dfd import FlowKind
from orchestrator.core.results import ValidationResult
from orchestrator.evaluation.static.manifest import (
    ExpectedDependency,
    ExpectedUnresolved,
    LabeledCase,
)
from orchestrator.evaluation.static.results import relative_location
from orchestrator.logical_analysis.graph.cyclic_dependency import cyclic_groups
from orchestrator.pipeline.preparation.models import PreparedAnalysis


class EvidenceOrigin(StrEnum):
    NATIVE = "native"
    CODE2DFD = "code2dfd"
    SUPPLIED_BINDING = "code2dfd_binding_supplied"


@dataclass(frozen=True, slots=True)
class DependencyEvidence:
    source: str
    destination: str | None
    file: str
    line: int
    check_id: str
    origin: EvidenceOrigin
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
    prepared: PreparedAnalysis, case: LabeledCase | None, result: ValidationResult
) -> TopologyEvaluation:
    """Use existing prepared facts; no secondary extraction or configuration parser."""
    roots = {s.name: s.root for s in prepared.services}
    selected = (
        {s.root for s in prepared.cache.deployment_context.services}
        if prepared.cache.deployment_context
        else set()
    )
    supplied = {
        (b.source, b.file, b.line)
        for b in prepared.model.rest.clients
        if b.check_id == "annotated-http-client" and roots.get(b.source) in selected
    }
    binding_status = {
        (b.source, b.file, b.line): b.destination_kind for b in prepared.model.rest.clients
    }
    flow_status = (
        {
            (f.source, f.destination, location.file, location.line): f.destination_kind
            for f in prepared.model.architecture.flows
            for location in f.locations
            if f.kind is FlowKind.HTTP
        }
        if prepared.model.architecture
        else {}
    )
    evidence = []
    for call in prepared.model.calls:
        file = relative_location(call.file.as_posix(), prepared.cache.target)
        origin = EvidenceOrigin.NATIVE
        if call.check_id == "code2dfd.http":
            origin = (
                EvidenceOrigin.SUPPLIED_BINDING
                if (call.source, file, call.line) in supplied
                else EvidenceOrigin.CODE2DFD
            )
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
        if e.origin is not EvidenceOrigin.NATIVE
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
            for f in prepared.model.architecture.flows
            for location in f.locations or (None,)
        )
        if prepared.model.architecture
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
        bool(prepared.model.coverage or result.coverage),
    )


def changes_from_native(
    current: TopologyEvaluation, native: TopologyEvaluation | None
) -> dict[str, Any] | None:
    if native is None or native.counts.incomplete_cases or current.counts.incomplete_cases:
        return None
    before, after = set(native.edges), set(current.edges)
    native_cycles = {c.services for c in native.cycles}
    current_cycles = {c.services for c in current.cycles}
    return {
        "added_edges": [asdict(e) for e in sorted(after - before)],
        "removed_edges": [asdict(e) for e in sorted(before - after)],
        "added_cycles": [
            {
                "services": c.services,
                "witness": [asdict(e) | {"present_in_native": e in before} for e in c.witness],
            }
            for c in current.cycles
            if c.services not in native_cycles
        ],
        "removed_cycles": [c for c in sorted(native_cycles - current_cycles)],
        "claim": "Finding changes are associated with dependency witnesses, not proof of runtime failures or independently recovered supplied bindings.",
    }
