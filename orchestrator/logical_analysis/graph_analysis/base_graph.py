"""Shared topology extraction and graph-result coverage notes."""

import asyncio
import re
import weakref
from abc import abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar
from urllib.parse import urlsplit

import networkx as nx

from orchestrator.core.base_validator import BaseValidator, TargetPath
from orchestrator.core.cache import CURRENT_EXTRACTION
from orchestrator.core.config import read_config
from orchestrator.core.models import ValidationResult, Violation
from orchestrator.core.scanner import run_semgrep
from orchestrator.core.services import discover_services, owner
from orchestrator.core.source import rule_path

IGNORED_SERVICE_DIRECTORIES = frozenset(
    {
        "tests",
        "test",
        "infra",
        "helm",
        "ci",
        "pipeline",
        "docs",
        "config",
        "scripts",
        "target",
        "build",
        "node_modules",
        "deploy",
    }
)
PROPERTY_PLACEHOLDER = re.compile(r"\$\{([^}:]+)(?::([^}]*))?\}")
SERVICE_SUFFIX = re.compile(r"-(api|service|client)$")


@dataclass(frozen=True, slots=True)
class UnresolvedCall:
    file: Path
    line: int


@dataclass(slots=True)
class GraphCache:
    graphs: dict[Path, nx.DiGraph] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass(slots=True)
class ServiceResolver:
    """Map known local names and unambiguous configuration values to services."""

    configs: dict[str, dict[str, str]]
    aliases: dict[str, set[str]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name, config in self.configs.items():
            for alias in {
                name,
                name.rsplit("/", 1)[-1],
                config.get("spring.application.name", name),
                config.get("quarkus.application.name", name),
            }:
                self.aliases.setdefault(alias.lower(), set()).add(name)

    def resolve(self, source: str, value: str) -> str | None:
        config = self.configs[source]
        for _ in range(10):
            expanded = PROPERTY_PLACEHOLDER.sub(
                lambda match: config.get(match[1], match[2] if match[2] is not None else match[0]),
                value,
            )
            if expanded == value:
                break
            value = expanded
        value = config.get(
            f"quarkus.rest-client.{value}.url",
            config.get(f"quarkus.rest-client.{value}.uri", value),
        )
        host = urlsplit(value).hostname if "://" in value else value.split("/")[0].split(":")[0]
        candidates = self.aliases.get((host or "").lower(), set())
        if not candidates and host and "." not in host and "$" not in host:
            normalized = SERVICE_SUFFIX.sub("", host.lower())
            candidates = {
                name
                for alias, names in self.aliases.items()
                if SERVICE_SUFFIX.sub("", alias) == normalized
                for name in names
            }
        return next(iter(candidates)) if len(candidates) == 1 else None


class GraphAnalysisValidator(BaseValidator):
    # A CLI invocation has its own loop; subsequent invocations get a fresh cache.
    _runs: ClassVar[weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, GraphCache]] = (
        weakref.WeakKeyDictionary()
    )

    @property
    def name(self) -> str:
        return f"Graph Analysis: {self.specificity_name}"

    @property
    @abstractmethod
    def specificity_name(self) -> str:
        """Specific topology check."""

    @classmethod
    async def get_graph(cls, target_dir: TargetPath) -> nx.DiGraph:
        target = Path(target_dir).resolve()
        cache = CURRENT_EXTRACTION.get()
        if cache is not None and cache.target == target:
            async with cache.graph_lock:
                if cache.graph is None:
                    cache.graph = await cls._build_graph(target)
                return cache.graph
        loop = asyncio.get_running_loop()
        if loop not in cls._runs:
            cls._runs[loop] = GraphCache()
        state = cls._runs[loop]
        async with state.lock:
            if target not in state.graphs:
                state.graphs[target] = await cls._build_graph(target)
            return state.graphs[target]

    @staticmethod
    async def _build_graph(target: Path) -> nx.DiGraph:
        inventory = discover_services(target)
        services = {service.name: target / service.root for service in inventory}
        resolver = ServiceResolver({name: read_config(path) for name, path in services.items()})
        graph = nx.DiGraph()
        graph.add_nodes_from(services)
        scan = await run_semgrep(target, rule_path("graph-rules.yml"))
        unresolved = []
        for finding in scan.findings:
            relative = finding.path.relative_to(target)
            source = owner(relative.as_posix(), inventory)
            if source not in services or not finding.message.startswith("TARGET="):
                continue
            value = finding.message.partition("=")[2].strip().strip("\"'")
            destination = resolver.resolve(source, value)
            if destination is None:
                unresolved.append(UnresolvedCall(relative, finding.line))
            else:
                graph.add_edge(source, destination)
        graph.graph["unresolved_calls"] = tuple(unresolved)
        return graph

    def graph_result(self, graph: nx.DiGraph, violations: Iterable[Violation]) -> ValidationResult:
        unresolved = graph.graph.get("unresolved_calls", ())
        notes = ()
        if unresolved:
            notes = (
                f"{len(unresolved)} extracted call(s) could not be mapped to a local service; graph findings cover resolved calls only.",
            )
        return self.result(violations, notes=notes)
