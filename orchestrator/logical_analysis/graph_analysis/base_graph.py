"""Graph-validator adapter over shared static topology extraction."""

import asyncio
import weakref
from abc import abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

import networkx as nx

from orchestrator.core.base_validator import BaseValidator, TargetPath
from orchestrator.core.cache import CURRENT_EXTRACTION
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.models import ValidationResult, Violation
from orchestrator.core.topology import (
    CommunicationKind,
    extract_topology,
)
from orchestrator.core.topology import (
    ServiceResolver as ServiceResolver,
)
from orchestrator.core.topology import (
    UnresolvedCall as UnresolvedCall,
)


@dataclass(slots=True)
class GraphCache:
    graphs: dict[Path, nx.DiGraph] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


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
        return await extract_topology(target)

    def graph_result(self, graph: nx.DiGraph, violations: Iterable[Violation]) -> ValidationResult:
        violations = tuple(violations)
        coverage = list(graph.graph.get("coverage", ()))
        for violation in violations:
            if violation.issue.startswith(("Cycle findings capped", "Chain search budget reached")):
                coverage.append(CoverageIssue(CoverageReason.UNSUPPORTED, ".", 1, violation.issue))
        unresolved = graph.graph.get("unresolved_calls", ())
        notes: tuple[str, ...] = (
            "Topology edges express possible dependencies; execution conditions and request-level chains are unknown.",
        )
        if any(
            call.communication is CommunicationKind.ASYNCHRONOUS_MESSAGE
            for call in graph.graph.get("calls", ())
        ):
            notes += (
                "Kafka edges match declared broker/topic bindings; delivery, consumer-group routing and messaging payload compatibility are not inferred.",
            )
        if unresolved:
            notes = (
                *notes,
                f"{len(unresolved)} extracted call(s) could not be mapped to a local service; graph findings cover resolved calls only.",
            )
        return ValidationResult(
            validator_name=self.name,
            violations=tuple(violations),
            notes=notes,
            coverage=tuple(coverage),
        )
