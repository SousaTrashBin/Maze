from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.application import ApplicationModel
from orchestrator.core.communication.topology import call_graph
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.logical_analysis.graph.base import GraphAnalysisValidator, edge_evidence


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

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        violations = []
        graph = call_graph(model)
        evidence_for = edge_evidence(model)
        for service in graph.nodes:
            out_deg = graph.out_degree(service)
            in_deg = graph.in_degree(service)
            if out_deg >= self.degree_threshold:
                sources, evidence = evidence_for(graph.out_edges(service))
                violations.append(
                    Violation(
                        rule_id=RuleId.FAN_OUT,
                        severity=Severity.WARNING,
                        file="Topology Graph",
                        line_number=0,
                        line_content=f"Service: {service} | Out-Degree: {out_deg}",
                        presentation=FindingPresentation(
                            identity=(service, "outgoing"),
                            title="Hub-like dependency candidate",
                            category="outgoing degree",
                            sources=sources,
                            entities=(
                                ReportEntity("Service", service),
                                ReportEntity(
                                    "Outgoing peers",
                                    ", ".join(sorted(graph.successors(service))),
                                    tuple(sorted(graph.successors(service))),
                                ),
                                ReportEntity(
                                    "Degree / threshold", f"{out_deg} / {self.degree_threshold}"
                                ),
                                *evidence,
                            ),
                        ),
                        issue=f"Hub-like dependency candidate: '{service}' calls {out_deg} other services; responsibilities and runtime bottlenecks are not established.",
                    )
                )
            if in_deg >= self.degree_threshold:
                sources, evidence = evidence_for(graph.in_edges(service))
                violations.append(
                    Violation(
                        rule_id=RuleId.FAN_IN,
                        severity=Severity.WARNING,
                        file="Topology Graph",
                        line_number=0,
                        line_content=f"Service: {service} | In-Degree: {in_deg}",
                        presentation=FindingPresentation(
                            identity=(service, "incoming"),
                            title="Hub-like dependency candidate",
                            category="incoming degree",
                            sources=sources,
                            entities=(
                                ReportEntity("Service", service),
                                ReportEntity(
                                    "Incoming peers",
                                    ", ".join(sorted(graph.predecessors(service))),
                                    tuple(sorted(graph.predecessors(service))),
                                ),
                                ReportEntity(
                                    "Degree / threshold", f"{in_deg} / {self.degree_threshold}"
                                ),
                                *evidence,
                            ),
                        ),
                        issue=f"Hub-like dependency candidate: '{service}' is called by {in_deg} other services; responsibilities and runtime bottlenecks are not established.",
                    )
                )
        return self.graph_result(graph, violations)
