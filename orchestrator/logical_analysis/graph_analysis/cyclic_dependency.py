"""Find cyclic service groups without enumerating exponentially many cycles."""

from dataclasses import dataclass, replace
from pathlib import Path

import networkx as nx

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.communication.topology import ServiceCall
from orchestrator.core.presentation import FindingPresentation, ReportEntity, SourceExcerpt
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.core.source import source_excerpt
from orchestrator.logical_analysis.graph_analysis.base_graph import GraphAnalysisValidator


@dataclass(frozen=True, slots=True)
class CyclicGroup:
    services: tuple[str, ...]
    witness: tuple[str, ...]


def cyclic_groups(graph: nx.DiGraph) -> tuple[CyclicGroup, ...]:
    """Return one deterministic witness per cyclic strongly connected component.

    Each component is searched once. Sorting establishes reproducible output;
    SCC discovery and witness search visit nodes/edges rather than all cycles.
    """
    ordered: nx.DiGraph = nx.DiGraph()
    ordered.add_nodes_from(sorted(graph.nodes))
    ordered.add_edges_from(sorted(graph.edges))
    witnesses = []
    for component in sorted(nx.strongly_connected_components(ordered), key=lambda c: min(c)):
        if len(component) == 1 and not ordered.has_edge(
            next(iter(component)), next(iter(component))
        ):
            continue
        edges = nx.find_cycle(ordered.subgraph(component), source=min(component))
        witnesses.append(CyclicGroup(tuple(sorted(component)), tuple(edge[0] for edge in edges)))
    return tuple(witnesses)


class CyclicDependencyValidator(GraphAnalysisValidator):
    check_id = LogicalCheckId.CYCLIC_DEPENDENCY

    @property
    def specificity_name(self) -> str:
        return "Cyclic Dependency"

    @property
    def description(self) -> str:
        return "Detects directed cycles in possible service dependencies."

    async def validate_context(self, context: AnalysisContext) -> ValidationResult:
        target_dir = context.target
        graph = await self.context_graph(context)
        calls: dict[tuple[str, str], list[ServiceCall]] = {}
        for call in graph.graph.get("calls", ()):
            if isinstance(call, ServiceCall) and call.destination is not None:
                calls.setdefault((call.source, call.destination), []).append(call)
        violations = []
        for group in cyclic_groups(graph):
            sources: list[SourceExcerpt] = []
            unavailable: list[str] = []
            for source, destination in zip(
                group.witness, (*group.witness[1:], group.witness[0]), strict=True
            ):
                relationship = f"{source} → {destination}"
                edge_sources = tuple(
                    excerpt
                    for call in calls.get((source, destination), ())
                    for excerpt in source_excerpt(
                        Path(target_dir), call.file.as_posix(), call.line, relationship
                    )
                )
                sources.extend(edge_sources)
                if not edge_sources:
                    unavailable.append(relationship)
            violations.append(
                Violation(
                    rule_id=RuleId.CYCLE,
                    severity=Severity.WARNING,
                    file="Topology Graph",
                    line_number=0,
                    line_content=" -> ".join((*group.witness, group.witness[0])),
                    presentation=FindingPresentation(
                        identity=group.services,
                        title="Cyclic service dependency candidate",
                        category="dependency cycle",
                        sources=tuple(dict.fromkeys(sources)),
                        entities=(
                            ReportEntity("Services", ", ".join(group.services), group.services),
                            ReportEntity(
                                "Witness path", " → ".join((*group.witness, group.witness[0]))
                            ),
                            *(
                                (
                                    ReportEntity(
                                        "Source unavailable",
                                        ", ".join(unavailable),
                                        tuple(unavailable),
                                    ),
                                )
                                if unavailable
                                else ()
                            ),
                        ),
                    ),
                    details=("Cyclic service group: " + ", ".join(group.services),),
                    issue="Cyclic service dependency detected; this does not prove a runtime deadlock.",
                )
            )
        result = self.graph_result(graph, violations)
        return replace(
            result,
            notes=(
                *result.notes,
                "One representative cycle is reported per cyclic service group; all strongly connected components are checked.",
            ),
        )
