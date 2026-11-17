"""Recognize bounded chatty-call candidates, without asserting runtime frequency."""

from collections import defaultdict

from orchestrator.core.analysis.base_validator import BaseValidator
from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.application import ApplicationModel
from orchestrator.core.communication.http import RestOperation
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.services import owner
from orchestrator.core.java.models import HttpReceiverKind, JavaResponseKind
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.core.source import source_excerpt


class ChattyCallsValidator(BaseValidator):
    check_id = LogicalCheckId.CHATTY_CALLS

    name = "Graph Analysis: Chatty Call Candidates"
    description = "Warn about supported outbound HTTP call sites inside imperative loops."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        facts = model.rest
        violations = []
        coverage = [
            issue for issue in facts.coverage if issue.reason is CoverageReason.UNSUPPORTED_SOURCE
        ]
        seen = set()
        call_index: dict[tuple[str, int, int, str | None], list[RestOperation]] = defaultdict(list)
        for operation in facts.operations:
            if operation.response_kind is JavaResponseKind.CALL and operation.receiver in {
                HttpReceiverKind.SUPPORTED,
                HttpReceiverKind.WEBCLIENT,
                HttpReceiverKind.RESTCLIENT,
            }:
                call_index[
                    (operation.file, operation.line, operation.column, operation.call_name)
                ].append(operation)
        for raw in model.java.http_calls:
            key = (raw.file, raw.line, raw.column, raw.name)
            if raw.receiver is HttpReceiverKind.OTHER or key in call_index:
                continue
            if raw.receiver is HttpReceiverKind.UNKNOWN:
                if any(
                    (loop.file, loop.line, loop.column, loop.name) == key for loop in facts.loops
                ):
                    coverage.append(
                        CoverageIssue(
                            CoverageReason.UNSUPPORTED,
                            raw.file,
                            raw.line,
                            "Loop call receiver is unresolved; HTTP qualification remains unknown.",
                            column=raw.column,
                            call_name=raw.name,
                        )
                    )
                continue
            call_index[key].append(
                RestOperation(
                    owner(raw.file, model.services) or "unresolved",
                    None,
                    raw.file,
                    raw.line,
                    raw.method or "unknown",
                    None,
                    column=raw.column,
                    call_name=raw.name,
                    receiver=raw.receiver,
                    response_kind=JavaResponseKind.CALL,
                )
            )
        for loop in facts.loops:
            candidates = call_index.get((loop.file, loop.line, loop.column, loop.name), [])
            if not candidates or (loop.file, loop.line, loop.column, loop.name) in seen:
                continue
            seen.add((loop.file, loop.line, loop.column, loop.name))
            if (
                len(candidates) != 1
                or candidates[0].destination is None
                or candidates[0].path_uncertain
            ):
                coverage.append(
                    CoverageIssue(
                        CoverageReason.UNSUPPORTED,
                        loop.file,
                        loop.line,
                        "Qualified loop HTTP call has conditional or unresolved method/destination details; structural candidate only.",
                    )
                )
            for call in candidates:
                violations.append(
                    Violation(
                        rule_id=RuleId.LOOP_CALL,
                        severity=Severity.WARNING,
                        file=loop.file,
                        line_number=loop.line,
                        line_content="",
                        presentation=FindingPresentation(
                            sources=source_excerpt(
                                model.source_files, loop.file, loop.line, call.source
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
