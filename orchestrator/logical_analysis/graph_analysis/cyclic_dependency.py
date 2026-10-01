import asyncio
import json
import os
import re
from collections import defaultdict

from orchestrator.logical_analysis.graph_analysis.base_graph import (
    GraphAnalysisValidator,
)


class CyclicDependencyValidator(GraphAnalysisValidator):
    """
    Concrete Validator to detect Cyclic Dependencies across Microservices.
    Builds a Directed Graph of service interactions and runs DFS to find cycles.
    """

    FEIGN_TARGET_REGEX = re.compile(r'@FeignClient\([^"]*"([^"]+)"')
    REST_TARGET_REGEX = re.compile(r'"http://([^/"]+)')
    QUARKUS_CONFIGKEY_REGEX = re.compile(
        r'@RegisterRestClient\(.*configKey\s*=\s*"([^"]+)"', re.DOTALL
    )
    QUARKUS_BASEURI_REGEX = re.compile(
        r'@RegisterRestClient\(.*baseUri\s*=\s*"http://([^/"]+)', re.DOTALL
    )

    @property
    def specificity_name(self) -> str:
        return "Cyclic Dependency"

    @property
    def description(self) -> str:
        return "Builds a topological graph of inter-service calls and detects cyclical network chains."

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

                service_dirs = []
                try:
                    service_dirs = [
                        d
                        for d in os.listdir(target_dir)
                        if os.path.isdir(os.path.join(target_dir, d))
                        and not d.startswith(".")
                    ]
                except Exception:
                    pass

                def resolve_target(target_str, dirs):
                    if (
                        not target_str
                        or "localhost" in target_str
                        or "127.0.0.1" in target_str
                    ):
                        return None
                    target_str = target_str.split(":")[0]

                    if re.search(r"[\$\{\}\<\>]", target_str):
                        return None

                    if target_str in dirs:
                        return target_str

                    base_target = re.sub(
                        r"-(api|service|client)$", "", target_str
                    ).lower()

                    for d in dirs:
                        base_dir = re.sub(r"-(api|service|client)$", "", d).lower()
                        if base_target == base_dir:
                            return d

                    for d in dirs:
                        base_dir = re.sub(r"-(api|service|client)$", "", d).lower()
                        if base_target and base_dir:
                            if base_target.endswith(
                                f"-{base_dir}"
                            ) or base_dir.endswith(f"-{base_target}"):
                                return d

                    for d in dirs:
                        base_dir = re.sub(r"-(api|service|client)$", "", d).lower()
                        if base_target and base_dir:
                            if base_target.startswith(
                                f"{base_dir}-"
                            ) or base_dir.startswith(f"{base_target}-"):
                                return d

                    return None

                adj_list = defaultdict(set)

                for issue in semgrep_results.get("results", []):
                    filepath = issue["path"]
                    start_line = issue["start"]["line"]
                    end_line = issue.get("end", {}).get("line", start_line)

                    line_content = ""
                    try:
                        with open(filepath, "r", encoding="utf-8") as f:
                            lines = f.readlines()
                            if start_line <= len(lines):
                                max_line = min(end_line, len(lines))
                                line_content = "".join(lines[start_line - 1 : max_line])
                    except Exception:
                        pass

                    target_service = None
                    feign_match = self.FEIGN_TARGET_REGEX.search(line_content)
                    if feign_match:
                        target_service = feign_match.group(1)
                    else:
                        quarkus_key = self.QUARKUS_CONFIGKEY_REGEX.search(line_content)
                        if quarkus_key:
                            target_service = quarkus_key.group(1)
                        else:
                            quarkus_uri = self.QUARKUS_BASEURI_REGEX.search(
                                line_content
                            )
                            if quarkus_uri:
                                target_service = quarkus_uri.group(1)
                            else:
                                rest_match = self.REST_TARGET_REGEX.search(line_content)
                                if rest_match:
                                    target_service = rest_match.group(1)

                    rel_path = os.path.relpath(filepath, target_dir)
                    source_service = rel_path.split(os.sep)[0]

                    if source_service == rel_path or source_service.startswith("."):
                        continue

                    resolved_target = resolve_target(target_service, service_dirs)
                    if not resolved_target:
                        continue

                    adj_list[source_service].add(resolved_target)

                visited = set()
                rec_stack = set()
                found_cycles = []

                def dfs(node, path):
                    visited.add(node)
                    rec_stack.add(node)
                    path.append(node)

                    for neighbor in adj_list.get(node, []):
                        if neighbor not in visited:
                            dfs(neighbor, path)
                        elif neighbor in rec_stack:
                            cycle_start = path.index(neighbor)
                            cycle = path[cycle_start:] + [neighbor]
                            found_cycles.append(cycle)

                    rec_stack.remove(node)
                    path.pop()

                for node in list(adj_list.keys()):
                    if node not in visited:
                        dfs(node, [])

                # Deduplicate detected cycles before formatting violations
                unique_cycles = set()
                for cycle in found_cycles:
                    cycle_str = " ➔ ".join(cycle)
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

            except json.JSONDecodeError:
                pass

        return {
            "validator_name": self.name,
            "violations_count": len(violations),
            "violations": violations,
        }
