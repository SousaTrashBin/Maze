import networkx as nx

from orchestrator.logical_analysis.graph_analysis.base_graph import (
    GraphAnalysisValidator,
)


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

    async def validate(self, target_dir: str) -> dict:
        violations = []
        G = await self.get_graph(target_dir)

        try:
            cycles = list(nx.simple_cycles(G))
            # Deduplicate just in case, though simple_cycles returns elementary cycles
            unique_cycles = set()
            for cycle in cycles:
                if len(cycle) > 1:
                    cycle_str = " ➔ ".join(cycle + [cycle[0]])
                    unique_cycles.add(cycle_str)

            for cycle_str in unique_cycles:
                violations.append(
                    {
                        "severity": "ERROR",
                        "file": "Topology Graph",
                        "line_number": 0,
                        "line_content": cycle_str,
                        "issue": "Architectural Deadlock: A cyclic dependency was detected in the network topology.",
                    }
                )
        except nx.NetworkXNoCycle:
            pass
        except Exception:
            pass

        return {
            "validator_name": self.name,
            "violations_count": len(violations),
            "violations": violations,
        }
