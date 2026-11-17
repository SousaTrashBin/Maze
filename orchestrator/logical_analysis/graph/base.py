"""Graph-validator adapter over shared static topology extraction."""

from abc import abstractmethod
from collections import defaultdict
from collections.abc import Callable, Iterable
from functools import cache

import networkx as nx

from orchestrator.core.analysis.base_validator import BaseValidator
from orchestrator.core.application import ApplicationModel
from orchestrator.core.communication.topology import CommunicationKind, ServiceCall
from orchestrator.core.coverage import CoverageIssue
from orchestrator.core.presentation import ReportEntity, SourceExcerpt
from orchestrator.core.results import ValidationResult, Violation
from orchestrator.core.source import source_excerpt


def edge_evidence(
    model: ApplicationModel,
) -> Callable[
    [Iterable[tuple[str, str]]], tuple[tuple[SourceExcerpt, ...], tuple[ReportEntity, ...]]
]:
    """Index captured calls once and prepare excerpts only for reported edges."""
    calls: dict[tuple[str, str], list[ServiceCall]] = defaultdict(list)
    for call in sorted(
        set(model.calls),
        key=lambda c: (c.file.as_posix(), c.line, c.communication, c.origin, c.check_id),
    ):
        if call.destination is not None:
            calls[call.source, call.destination].append(call)

    @cache
    def witness(edge: tuple[str, str]) -> tuple[list[SourceExcerpt], list[str], list[str]]:
        relationship = f"{edge[0]} → {edge[1]}"
        sources: list[SourceExcerpt] = []
        descriptions: list[str] = []
        unavailable: list[str] = []
        for call in calls.get(edge, ()):
            location = f"{call.file.as_posix()}:{call.line}"
            description = f"{relationship}: {call.communication.value}; origin {call.origin.value}; {location}"
            descriptions.append(description)
            excerpts = source_excerpt(
                model.source_files, call.file.as_posix(), call.line, description
            )
            sources.extend(excerpts)
            if not excerpts:
                unavailable.append(f"{relationship} at {location}")
        return sources, descriptions, unavailable

    def evidence(
        edges: Iterable[tuple[str, str]],
    ) -> tuple[tuple[SourceExcerpt, ...], tuple[ReportEntity, ...]]:
        sources, descriptions, unavailable, unwitnessed = [], [], [], []
        for edge in sorted(set(edges)):
            excerpts, labels, missing = witness(edge)
            sources.extend(excerpts)
            descriptions.extend(labels)
            unavailable.extend(missing)
            if not labels:
                unwitnessed.append(f"{edge[0]} → {edge[1]}")
        unavailable.extend(unwitnessed)
        entities = []
        if descriptions:
            entities.append(
                ReportEntity("Contributing calls", "; ".join(descriptions), tuple(descriptions))
            )
        if unavailable:
            entities.append(
                ReportEntity("Source unavailable", ", ".join(unavailable), tuple(unavailable))
            )
        return tuple(dict.fromkeys(sources)), tuple(entities)

    return evidence


class GraphAnalysisValidator(BaseValidator):
    @property
    def name(self) -> str:
        return f"Graph Analysis: {self.specificity_name}"

    @property
    @abstractmethod
    def specificity_name(self) -> str:
        """Specific topology check."""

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
            failure_reason=graph.graph.get("failure_reason"),
            check_id=self.check_id,
            violations=tuple(violations),
            notes=notes,
            coverage=tuple(coverage),
            capabilities=tuple(
                c for c in graph.graph.get("capabilities", ()) if c.check_id == self.check_id
            ),
        )
