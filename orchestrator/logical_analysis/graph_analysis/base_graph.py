import asyncio
import json
import os
import re
import shutil
import sys
from abc import abstractmethod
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
    _graph_lock: asyncio.Lock = asyncio.Lock()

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

        async with cls._graph_lock:
            # Second check inside the lock to avoid duplicate work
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
                shutil.which('semgrep') or 'semgrep',
                "scan",
                "--config",
                rules_path,
                "--json",
                "--quiet",
                target_dir,
            ]

            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )

            stdout, stderr = await process.communicate()

            if process.returncode != 0:
                print(
                    f'[WARN] semgrep exited with code {process.returncode}: {stderr.decode()[:200]}',
                    file=sys.stderr,
                )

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

                        return None

                    for issue in semgrep_results.get("results", []):
                        filepath = issue["path"]
                        message = issue.get("extra", {}).get("message", "")

                        target_service = None
                        if message.startswith("TARGET="):
                            target_service = message.split("TARGET=")[1].strip()
                            target_service = target_service.strip("\"'")

                        if not target_service:
                            continue

                        rel_path = os.path.relpath(filepath, target_dir)
                        source_service = rel_path.split(os.sep)[0]

                        if source_service == rel_path or source_service.startswith("."):
                            continue

                        resolved_target = resolve_target(target_service, available_services)
                        if not resolved_target:
                            continue

                        G.add_edge(source_service, resolved_target)

                except json.JSONDecodeError:
                    pass

            cls._graph_cache[target_dir] = G
            return G

