import asyncio
import json
import os
import re
from collections import defaultdict

from orchestrator.logical_analysis.graph_analysis.base_graph import (
    GraphAnalysisValidator,
)


class MessageChainsValidator(GraphAnalysisValidator):
    """
    Concrete Validator to detect the Message Chains bad smell.
    Uses the same Graph extraction as Cyclic Dependencies, but searches for
    synchronous call chains that exceed a safe threshold (e.g., A -> B -> C -> D).
    """

    FEIGN_TARGET_REGEX = re.compile(r'@FeignClient\([^"]*"([^"]+)"', re.DOTALL)
    REST_TARGET_REGEX = re.compile(r'"http://([^/"]+)')
    QUARKUS_CONFIGKEY_REGEX = re.compile(
        r'@RegisterRestClient\(.*configKey\s*=\s*"([^"]+)"', re.DOTALL
    )
    QUARKUS_BASEURI_REGEX = re.compile(
        r'@RegisterRestClient\(.*baseUri\s*=\s*"http://([^/"]+)', re.DOTALL
    )

    MAX_CHAIN_LENGTH = 3

    @property
    def specificity_name(self) -> str:
        return "Message Chains"

    @property
    def description(self) -> str:
        return "Detects long synchronous communication chains between microservices that increase latency and fragility."

    async def validate(self, target_dir: str) -> dict:
        violations = []

        current_dir = os.path.dirname(os.path.abspath(__file__))
        rules_path = os.path.abspath(
            os.path.join(current_dir, "..", "..", "rules", "graph-rules.yml")
        )

        cmd = [
            "/path/to/Library/Python/3.9/bin/semgrep",
            "scan",
            "--config",
            rules_path,
            "--json",
            "--quiet",
            target_dir,
        ]

        env = os.environ.copy()
        env["PATH"] = f"/path/to/Library/Python/3.9/bin:{env.get('PATH', '')}"

        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )

        stdout, stderr = await process.communicate()

        if stdout:
            try:
                semgrep_results = json.loads(stdout)

                adj_list = defaultdict(set)

                for issue in semgrep_results.get("results", []):
                    filepath = issue["path"]
                    line_num = issue["start"]["line"]

                    target_service = None
                    metavars = issue.get("extra", {}).get("metavariables", {})
                    if "$TARGET" in metavars:
                        target_obj = metavars["$TARGET"]
                        if isinstance(target_obj, dict):
                            target_service = target_obj.get(
                                "abstract_content",
                                target_obj.get("propagated_value", {}).get(
                                    "svalue", ""
                                ),
                            )
                        else:
                            target_service = str(target_obj)
                        target_service = target_service.strip("\"'")

                    if not target_service:
                        try:
                            start_line = issue["start"]["line"]
                            end_line = issue["end"]["line"]
                            with open(os.path.join(target_dir, filepath), "r") as f:
                                file_lines = f.readlines()
                                line_content = "".join(
                                    file_lines[start_line - 1 : end_line]
                                )
                        except Exception:
                            line_content = issue.get("extra", {}).get("lines", "")

                        if line_content:
                            feign_match = self.FEIGN_TARGET_REGEX.search(line_content)
                            if feign_match:
                                target_service = feign_match.group(1)
                            else:
                                quarkus_key = self.QUARKUS_CONFIGKEY_REGEX.search(
                                    line_content
                                )
                                if quarkus_key:
                                    target_service = quarkus_key.group(1)
                                else:
                                    quarkus_uri = self.QUARKUS_BASEURI_REGEX.search(
                                        line_content
                                    )
                                    if quarkus_uri:
                                        target_service = quarkus_uri.group(1)
                                    else:
                                        rest_match = self.REST_TARGET_REGEX.search(
                                            line_content
                                        )
                                        if rest_match:
                                            target_service = rest_match.group(1)

                    if not target_service:
                        continue

                    rel_path = os.path.relpath(filepath, target_dir)
                    source_service = rel_path.split(os.sep)[0]

                    if source_service == rel_path or source_service.startswith("."):
                        continue

                    normalized_source = source_service.replace("spring-petclinic-", "")

                    adj_list[normalized_source].add(target_service)

                found_chains = []

                def dfs_chains(node, current_path):
                    if len(current_path) >= self.MAX_CHAIN_LENGTH:
                        found_chains.append(current_path.copy())

                    for neighbor in adj_list.get(node, []):
                        if (
                            neighbor not in current_path
                        ):  # Avoid cycles; cyclic dependencies are validated separately
                            current_path.append(neighbor)
                            dfs_chains(neighbor, current_path)
                            current_path.pop()

                for node in adj_list.keys():
                    dfs_chains(node, [node])

                unique_chains = []
                for chain in found_chains:
                    if chain not in unique_chains:
                        unique_chains.append(chain)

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

            except json.JSONDecodeError:
                pass

        return {
            "validator_name": self.name,
            "violations_count": len(violations),
            "violations": violations,
        }
