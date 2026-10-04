import networkx as nx

from orchestrator.core.base_validator import TargetPath
from orchestrator.core.models import Severity, ValidationResult, Violation
from orchestrator.logical_analysis.graph_analysis.base_graph import GraphAnalysisValidator


class CyclicDependencyValidator(GraphAnalysisValidator):
    """
    Concrete Validator to detect Cyclic Dependencies across Microservices.
    Uses NetworkX to query the shared graph for cycles.
    """

    @property
    def specificity_name(self) -> str:
        return "Cyclic Dependency"

    @property
    def description(self) -> str:
        return "Queries the topological graph of inter-service calls to detect cyclical network chains."

    async def validate(self, target_dir: TargetPath) -> ValidationResult:
        violations = []
        graph = await self.get_graph(target_dir)
        for index, cycle in enumerate(nx.simple_cycles(graph)):
            if index >= 1000:
                violations.append(
                    Violation(
                        severity=Severity.WARNING,
                        file="Topology Graph",
                        line_number=0,
                        line_content="1000 cycles",
                        issue="Cycle findings capped; additional cycles may exist.",
                    )
                )
                break
            violations.append(
                Violation(
                    severity=Severity.ERROR,
                    file="Topology Graph",
                    line_number=0,
                    line_content=" ➔ ".join(cycle + [cycle[0]]),
                    issue="Cyclic service dependency detected; this does not prove a runtime deadlock.",
                )
            )
        return self.graph_result(graph, violations)
