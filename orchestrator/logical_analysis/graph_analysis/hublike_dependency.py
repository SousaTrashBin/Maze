from orchestrator.core.base_validator import TargetPath
from orchestrator.core.checks import LogicalCheckId
from orchestrator.core.models import Severity, ValidationResult, Violation
from orchestrator.logical_analysis.graph_analysis.base_graph import GraphAnalysisValidator


class HublikeDependencyValidator(GraphAnalysisValidator):
    check_id = LogicalCheckId.HUBLIKE_DEPENDENCY

    """
    Detect configurable high-degree structural dependency candidates.
    Uses NetworkX to find nodes with excessively high in-degree or out-degree.
    """

    def __init__(self, degree: int = 5) -> None:
        if degree < 1:
            raise ValueError("degree must be >= 1")
        self.degree_threshold = degree

    @property
    def specificity_name(self) -> str:
        return "Hub-like Dependency"

    @property
    def description(self) -> str:
        return (
            "Flags high incoming or outgoing service degree; runtime bottlenecks are not inferred."
        )

    async def validate(self, target_dir: TargetPath) -> ValidationResult:
        violations = []
        graph = await self.get_graph(target_dir)
        for service in graph.nodes:
            out_deg = graph.out_degree(service)
            in_deg = graph.in_degree(service)
            if out_deg >= self.degree_threshold:
                violations.append(
                    Violation(
                        severity=Severity.WARNING,
                        file="Topology Graph",
                        line_number=0,
                        line_content=f"Service: {service} | Out-Degree: {out_deg}",
                        issue=f"Hub-like dependency candidate: '{service}' calls {out_deg} other services; responsibilities and runtime bottlenecks are not established.",
                    )
                )
            if in_deg >= self.degree_threshold:
                violations.append(
                    Violation(
                        severity=Severity.WARNING,
                        file="Topology Graph",
                        line_number=0,
                        line_content=f"Service: {service} | In-Degree: {in_deg}",
                        issue=f"Hub-like dependency candidate: '{service}' is called by {in_deg} other services; responsibilities and runtime bottlenecks are not established.",
                    )
                )
        return self.graph_result(graph, violations)
