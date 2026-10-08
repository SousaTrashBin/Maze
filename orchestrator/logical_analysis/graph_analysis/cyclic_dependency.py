"""Find cyclic service groups without enumerating exponentially many cycles."""

from dataclasses import dataclass, replace

import networkx as nx

from orchestrator.core.base_validator import TargetPath
from orchestrator.core.checks import LogicalCheckId
from orchestrator.core.models import Severity, ValidationResult, Violation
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

    async def validate(self, target_dir: TargetPath) -> ValidationResult:
        graph = await self.get_graph(target_dir)
        violations = tuple(
            Violation(
                severity=Severity.WARNING,
                file="Topology Graph",
                line_number=0,
                line_content=" -> ".join((*group.witness, group.witness[0])),
                details=("Cyclic service group: " + ", ".join(group.services),),
                issue="Cyclic service dependency detected; this does not prove a runtime deadlock.",
            )
            for group in cyclic_groups(graph)
        )
        result = self.graph_result(graph, violations)
        return replace(
            result,
            notes=(
                *result.notes,
                "One representative cycle is reported per cyclic service group; all strongly connected components are checked.",
            ),
        )
