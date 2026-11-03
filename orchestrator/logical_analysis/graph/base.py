"""Graph-validator adapter over shared static topology extraction."""

from abc import abstractmethod
from collections.abc import Iterable

import networkx as nx

from orchestrator.core.analysis.base_validator import BaseValidator
from orchestrator.core.communication.topology import CommunicationKind
from orchestrator.core.coverage import CoverageIssue
from orchestrator.core.results import ValidationResult, Violation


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
