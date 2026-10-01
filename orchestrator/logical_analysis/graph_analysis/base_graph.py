import asyncio
import json
import os
import re
from abc import abstractmethod
from collections import defaultdict
import networkx as nx

from orchestrator.core.base_validator import BaseValidator


class GraphAnalysisValidator(BaseValidator):
    """
    Abstract base class for all Graph-related validations (Cyclic Dependencies,
    Message Chains, Hub-like Dependencies).
    Provides a shared caching mechanism to extract and build a `networkx.DiGraph`
    of the microservice dependencies, so that `semgrep` only runs once per target.
    """

    _graph_cache = {}

    FEIGN_TARGET_REGEX = re.compile(r'@FeignClient\([^"]*"([^"]+)"')
    REST_TARGET_REGEX = re.compile(r'"http://([^/"]+)')
    QUARKUS_CONFIGKEY_REGEX = re.compile(
        r'@RegisterRestClient\(.*configKey\s*=\s*"([^"]+)"', re.DOTALL
    )
    QUARKUS_BASEURI_REGEX = re.compile(
        r'@RegisterRestClient\(.*baseUri\s*=\s*"http://([^/"]+)', re.DOTALL
    )

    @property
    def name(self) -> str:
        return f"Graph Analysis: {self.specificity_name}"

    @property
    @abstractmethod
    def specificity_name(self) -> str:
        """
        The specific name of the graph validator (e.g., 'Cyclic Dependency').
        """

    @classmethod
    async def get_graph(cls, target_dir: str) -> nx.DiGraph:
        """
        Runs semgrep to extract dependencies and builds a NetworkX DiGraph.
        Results are cached so subsequent validators re-use the same graph.
        """
        if target_dir in cls._graph_cache:
            return cls._graph_cache[target_dir]

        G = nx.DiGraph()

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

                def resolve_target(target_str, dirs):
                    if not target_str or "localhost" in target_str or "127.0.0.1" in target_str:
                        return None
                    
                    if target_str.startswith("http://"):
                        target_str = target_str[len("http://"):]
                    elif target_str.startswith("https://"):
                        target_str = target_str[len("https://"):]
                    
                    target_str = target_str.split(":")[0].split("/")[0]

                    if re.search(r"[\$\{\}\<\>]", target_str):
                        return None

                    if target_str in dirs:
                        return target_str

                    base_target = re.sub(r"-(api|service|client)$", "", target_str).lower()

                    for d in dirs:
                        base_dir = re.sub(r"-(api|service|client)$", "", d).lower()
                        if base_target == base_dir:
                            return d

                    for d in dirs:
                        if target_str in d or d in target_str:
                            return d

                    return target_str

                for issue in semgrep_results.get("results", []):
                    filepath = issue["path"]
                    start_line = issue["start"]["line"]
                    end_line = issue.get("end", {}).get("line", start_line)

                    line_content = ""
                    try:
                        with open(os.path.join(target_dir, filepath), "r", encoding="utf-8") as f:
                            lines = f.readlines()
                            if start_line <= len(lines):
                                max_line = min(end_line, len(lines))
                                line_content = "".join(lines[start_line - 1 : max_line])
                    except Exception:
                        line_content = issue.get("extra", {}).get("lines", "")

                    target_service = None
                    metavars = issue.get("extra", {}).get("metavariables", {})
                    if "$TARGET" in metavars:
                        target_obj = metavars["$TARGET"]
                        if isinstance(target_obj, dict):
                            target_service = target_obj.get("abstract_content", target_obj.get("propagated_value", {}).get("svalue", ""))
                        else:
                            target_service = str(target_obj)
                        target_service = target_service.strip("\"'")

                    if not target_service:
                        feign_match = cls.FEIGN_TARGET_REGEX.search(line_content)
                        if feign_match:
                            target_service = feign_match.group(1)
                        else:
                            quarkus_key = cls.QUARKUS_CONFIGKEY_REGEX.search(line_content)
                            if quarkus_key:
                                target_service = quarkus_key.group(1)
                            else:
                                quarkus_uri = cls.QUARKUS_BASEURI_REGEX.search(line_content)
                                if quarkus_uri:
                                    target_service = quarkus_uri.group(1)
                                else:
                                    rest_match = cls.REST_TARGET_REGEX.search(line_content)
                                    if rest_match:
                                        target_service = rest_match.group(1)

                    rel_path = os.path.relpath(filepath, target_dir)
                    source_service = rel_path.split(os.sep)[0]

                    if source_service == rel_path or source_service.startswith("."):
                        continue
                    
                    source_service = source_service.replace("spring-petclinic-", "")

                    resolved_target = resolve_target(target_service, available_services)
                    if not resolved_target:
                        continue
                        
                    resolved_target = resolved_target.replace("spring-petclinic-", "")

                    G.add_edge(source_service, resolved_target)

            except json.JSONDecodeError:
                pass

        cls._graph_cache[target_dir] = G
        return G
