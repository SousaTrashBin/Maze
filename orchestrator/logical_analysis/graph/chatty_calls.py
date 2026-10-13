"""Recognize bounded chatty-call candidates, without asserting runtime frequency."""

from collections import defaultdict
from pathlib import Path

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.analysis.context_validator import ContextValidator
from orchestrator.core.communication.http import RestOperation
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.java.models import JavaResponseKind
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.core.source import source_excerpt


class ChattyCallsValidator(ContextValidator):
    check_id = LogicalCheckId.CHATTY_CALLS

    name = "Graph Analysis: Chatty Call Candidates"
    description = "Warn about supported outbound HTTP call sites inside imperative loops."

    async def validate_context(self, context: AnalysisContext) -> ValidationResult:
        target_dir = context.target
        facts = await context.rest()
        violations = []
        coverage = [
            issue for issue in facts.coverage if issue.reason is CoverageReason.UNSUPPORTED_SOURCE
        ]
        seen = set()
        call_index: dict[tuple[str, int, int, str | None], list[RestOperation]] = defaultdict(list)
        for operation in facts.operations:
            if operation.response_kind is JavaResponseKind.CALL:
                call_index[
                    (operation.file, operation.line, operation.column, operation.call_name)
                ].append(operation)
        for loop in facts.loops:
            candidates = call_index.get((loop.file, loop.line, loop.column, loop.name), [])
            if not candidates or (loop.file, loop.line, loop.column, loop.name) in seen:
                continue
            seen.add((loop.file, loop.line, loop.column, loop.name))
            if len(candidates) != 1 or candidates[0].destination is None:
                coverage.append(
                    CoverageIssue(
                        CoverageReason.UNSUPPORTED,
                        loop.file,
                        loop.line,
                        "Loop HTTP call identity is ambiguous or unresolved; no chatty-call conclusion.",
                    )
                )
                continue
            call = candidates[0]
            violations.append(
                Violation(
                    rule_id=RuleId.LOOP_CALL,
                    severity=Severity.WARNING,
                    file=loop.file,
                    line_number=loop.line,
                    line_content="",
                    presentation=FindingPresentation(
                        sources=source_excerpt(
                            Path(target_dir).resolve(), loop.file, loop.line, call.source
                        ),
                        identity=(
                            call.source,
                            call.destination or "",
                            call.file,
                            str(call.line),
                            str(call.column),
                            call.method,
                            call.path or "",
                        ),
                        title="HTTP call inside an imperative loop",
                        category="loop call candidate",
                        entities=(
                            ReportEntity("Consumer", call.source),
                            ReportEntity("Destination", call.destination or "unresolved"),
                            ReportEntity(
                                "Request", f"{call.method} {call.path or 'path unresolved'}"
                            ),
                            ReportEntity("Call site", f"{call.file}:{call.line}:{call.column}"),
                        ),
                    ),
                    issue=f"Chatty-call candidate: HTTP {call.method} to {call.destination} is inside an imperative loop; review batching. Iteration count, execution frequency and energy cost are unknown.",
                )
            )
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=tuple(violations),
            coverage=tuple(coverage),
            capabilities=tuple(c for c in facts.capabilities if c.check_id == self.check_id),
            notes=(
                "Only supported RestTemplate call sites in for/foreach/while/do loops are checked; declarative clients, streams, retries and request-level call multiplicity are not inferred.",
            ),
        )
