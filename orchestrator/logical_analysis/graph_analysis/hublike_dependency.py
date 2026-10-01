import networkx as nx

from orchestrator.logical_analysis.graph_analysis.base_graph import (
    GraphAnalysisValidator,
)


class HublikeDependencyValidator(GraphAnalysisValidator):
    """
    Concrete Validator to detect the Hub-like Dependency bad smell (God Service).
    Uses NetworkX to find nodes with excessively high in-degree or out-degree.
    """

    MAX_OUT_DEGREE = 5
    MAX_IN_DEGREE = 5

    @property
    def specificity_name(self) -> str:
        return "Hub-like Dependency"

    @property
    def description(self) -> str:
        return "Analyzes network topology to find God Services (Hubs) with too many incoming or outgoing connections."

    async def validate(self, target_dir: str) -> dict:
        violations = []
        G = await self.get_graph(target_dir)

        for service in G.nodes:
            out_deg = G.out_degree(service)
            in_deg = G.in_degree(service)

            if out_deg >= self.MAX_OUT_DEGREE:
                violations.append(
                    {
                        "severity": "WARNING",
                        "file": "Topology Graph",
                        "line_number": 0,
                        "line_content": f"Service: {service} | Out-Degree: {out_deg}",
                        "issue": f"Hub-like Smell (God Service): '{service}' calls {out_deg} other services, acting as a monolithic orchestrator.",
                    }
                )

            if in_deg >= self.MAX_IN_DEGREE:
                violations.append(
                    {
                        "severity": "WARNING",
                        "file": "Topology Graph",
                        "line_number": 0,
                        "line_content": f"Service: {service} | In-Degree: {in_deg}",
                        "issue": f"Hub-like Smell (Bottleneck): '{service}' is called by {in_deg} other services. A failure here will cascade across the system.",
                    }
                )

        return {
            "validator_name": self.name,
            "violations_count": len(violations),
            "violations": violations,
        }
