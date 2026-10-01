import networkx as nx

from orchestrator.logical_analysis.graph_analysis.base_graph import (
    GraphAnalysisValidator,
)


class MessageChainsValidator(GraphAnalysisValidator):
    """
    Concrete Validator to detect the Message Chains bad smell.
    Uses NetworkX to find simple paths that exceed a safe threshold length.
    """

    MAX_CHAIN_LENGTH = 4

    @property
    def specificity_name(self) -> str:
        return "Message Chains"

    @property
    def description(self) -> str:
        return "Detects long synchronous communication chains between microservices that increase latency and fragility."

    async def validate(self, target_dir: str) -> dict:
        violations = []
        G = await self.get_graph(target_dir)

        nodes = list(G.nodes)
        unique_chains = []

        for source in nodes:
            for target in nodes:
                if source != target:
                    try:
                        paths = list(nx.all_simple_paths(G, source, target, cutoff=self.MAX_CHAIN_LENGTH + 2))
                        for path in paths:
                            if len(path) >= self.MAX_CHAIN_LENGTH:
                                unique_chains.append(path)
                    except nx.NetworkXNoPath:
                        pass
                    except Exception:
                        pass

        def is_sublist(sub, full):
            n, m = len(sub), len(full)
            for i in range(m - n + 1):
                if full[i : i + n] == sub:
                    return True
            return False

        maximal_chains = []
        for c1 in unique_chains:
            is_subchain = False
            for c2 in unique_chains:
                if c1 != c2 and is_sublist(c1, c2):
                    is_subchain = True
                    break
            if not is_subchain:
                maximal_chains.append(" ➔ ".join(c1))

        maximal_chains = list(set(maximal_chains))

        for chain_str in maximal_chains:
            violations.append(
                {
                    "severity": "WARNING",
                    "file": "Topology Graph",
                    "line_number": 0,
                    "line_content": chain_str,
                    "issue": "Message Chain Smell: Synchronous call chain exceeds safe depth. Increases latency and cascading failure risk.",
                }
            )

        return {
            "validator_name": self.name,
            "violations_count": len(violations),
            "violations": violations,
        }
