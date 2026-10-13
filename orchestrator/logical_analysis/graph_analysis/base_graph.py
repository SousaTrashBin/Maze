"""Graph-validator adapter over shared static topology extraction."""

from abc import abstractmethod
from collections.abc import Iterable
from pathlib import Path

import networkx as nx

from orchestrator.core.base_validator import TargetPath
from orchestrator.core.cache import current_cache, extraction_scope
from orchestrator.core.context import AnalysisContext
from orchestrator.core.context_validator import ContextValidator
from orchestrator.core.coverage import CoverageIssue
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


class GraphAnalysisValidator(ContextValidator):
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
        cache = current_cache()
        if cache is not None and cache.target == target:
            async with cache.graph_lock:
                cache.verify_java_context()
                if cache.graph is None:
                    cache.graph = await cls._build_graph(target)
                return cache.graph
        return await cls._build_graph(target)

    @staticmethod
    async def _build_graph(target: Path) -> nx.DiGraph:
        return await extract_topology(target)

    async def context_graph(self, context: AnalysisContext) -> nx.DiGraph:
        """Retain overridden graph loaders for existing validator extensions."""
        if (
            getattr(self.get_graph, "__func__", None)
            is not getattr(GraphAnalysisValidator.get_graph, "__func__", None)
            or type(self)._build_graph is not GraphAnalysisValidator._build_graph
        ):
            with extraction_scope(context.legacy_cache()):
                return await self.get_graph(context.target)
        return await context.graph()

    def graph_result(
        self,
        graph: nx.DiGraph,
        violations: Iterable[Violation],
        *,
        additional_coverage: tuple[CoverageIssue, ...] = (),
    ) -> ValidationResult:
        violations = tuple(violations)
        coverage = (*graph.graph.get("coverage", ()), *additional_coverage)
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
            check_id=self.check_id,
            violations=tuple(violations),
            notes=notes,
            coverage=tuple(coverage),
            capabilities=tuple(
                c for c in graph.graph.get("capabilities", ()) if c.check_id == self.check_id
            ),
        )
