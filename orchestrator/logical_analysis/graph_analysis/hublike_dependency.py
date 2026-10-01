import asyncio
import json
import os
import re
from collections import defaultdict

from orchestrator.logical_analysis.graph_analysis.base_graph import (
    GraphAnalysisValidator,
)


class HublikeDependencyValidator(GraphAnalysisValidator):
    """
    Concrete Validator to detect the Hub-like Dependency bad smell (God Service).
    Uses the Graph topology to identify services with excessively high in-degree
    (bottleneck) or out-degree (overly coupled / orchestrator).
    """

    FEIGN_TARGET_REGEX = re.compile(r'@FeignClient\([^"]*"([^"]+)"')
    REST_TARGET_REGEX = re.compile(r'"http://([^/"]+)')
    QUARKUS_CONFIGKEY_REGEX = re.compile(
        r'@RegisterRestClient\(.*configKey\s*=\s*"([^"]+)"'
    )
    QUARKUS_BASEURI_REGEX = re.compile(
        r'@RegisterRestClient\(.*baseUri\s*=\s*"http://([^/"]+)'
    )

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

        try:
            available_services = [
                d
                for d in os.listdir(target_dir)
                if os.path.isdir(os.path.join(target_dir, d)) and not d.startswith(".")
            ]
        except Exception:
            available_services = []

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
                in_degree = defaultdict(int)
                out_degree = defaultdict(int)

                for issue in semgrep_results.get("results", []):
                    filepath = issue["path"]
                    line_num = issue["start"]["line"]

                    line_content = ""
                    try:
                        with open(filepath, "r", encoding="utf-8") as f:
                            for i, line in enumerate(f, start=1):
                                if i == line_num:
                                    line_content = line.strip()
                                    break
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

                    if not target_service:
                        continue

                    if target_service.startswith("http://"):
                        target_service = target_service[len("http://") :]
                    elif target_service.startswith("https://"):
                        target_service = target_service[len("https://") :]
                    target_service = target_service.split("/")[0]
                    target_service = target_service.split(":")[0]

                    rel_path = os.path.relpath(filepath, target_dir)
                    source_service = rel_path.split(os.sep)[0]

                    if source_service == rel_path or source_service.startswith("."):
                        continue

                    resolved_target = target_service
                    if target_service in available_services:
                        pass
                    else:
                        # Match target name to a known service directory to unify graph nodes
                        for svc in available_services:
                            if svc.endswith(target_service):
                                resolved_target = svc
                                break
                        else:
                            for svc in available_services:
                                if target_service in svc or svc in target_service:
                                    resolved_target = svc
                                    break

                    # deduplicate edges to avoid inflating in/out degree counts
                    if resolved_target not in adj_list[source_service]:
                        adj_list[source_service].add(resolved_target)
                        out_degree[source_service] += 1
                        in_degree[resolved_target] += 1

                all_services = set(out_degree.keys()).union(set(in_degree.keys()))

                for service in all_services:
                    if out_degree[service] >= self.MAX_OUT_DEGREE:
                        violations.append(
                            {
                                "severity": "WARNING",
                                "file": "Topology Graph",
                                "line_number": 0,
                                "line_content": f"Service: {service} | Out-Degree: {out_degree[service]}",
                                "issue": f"Hub-like Smell (God Service): '{service}' calls {out_degree[service]} other services, acting as a monolithic orchestrator.",
                            }
                        )

                    if in_degree[service] >= self.MAX_IN_DEGREE:
                        violations.append(
                            {
                                "severity": "WARNING",
                                "file": "Topology Graph",
                                "line_number": 0,
                                "line_content": f"Service: {service} | In-Degree: {in_degree[service]}",
                                "issue": f"Hub-like Smell (Bottleneck): '{service}' is called by {in_degree[service]} other services. A failure here will cascade across the system.",
                            }
                        )

            except json.JSONDecodeError:
                pass

        return {
            "validator_name": self.name,
            "violations_count": len(violations),
            "violations": violations,
        }
