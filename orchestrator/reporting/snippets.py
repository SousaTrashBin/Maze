"""Retained source frames and diagnostic styling; no source bindings inferred from prose."""

import re
from dataclasses import dataclass

from orchestrator.core.presentation import ReportFragment, SourceExcerpt
from orchestrator.core.results import Violation
from orchestrator.core.rules import RuleId

_CAVEAT_SUFFIXES: dict[str, tuple[str, ...]] = {
    RuleId.FAN_IN: ("; responsibilities and runtime bottlenecks are not established.",),
    RuleId.FAN_OUT: ("; responsibilities and runtime bottlenecks are not established.",),
    RuleId.CHAIN: (" Execution order, latency and failure propagation are unknown.",),
    RuleId.LOOP_CALL: (
        "; review batching. Iteration count, execution frequency and energy cost are unknown.",
    ),
    RuleId.REST_METHOD: ("; conditional destination and symbolic path remain uncertain.",),
    RuleId.CYCLE: ("; this does not prove a runtime deadlock.",),
    RuleId.HARDCODED_ENDPOINT: (
        "; routing/configuration evidence does not establish an application call.",
        "; urllib request destination; Python provider/payload contracts remain unsupported.",
        "; mutable field value is unproven.",
    ),
    RuleId.HEALTH_DECLARATION: (
        " Review whether this check is appropriate; runtime health is not established.",
    ),
    RuleId.GATEWAY_DECLARATION: (" A gateway is not mandatory.",),
}


def concise_issue(finding: Violation) -> str:
    """Trim only recognized stock tails; raw findings and confidence labels stay intact."""
    for suffix in _CAVEAT_SUFFIXES.get(finding.rule_id or "", ()):
        if finding.issue.endswith(suffix):
            head = finding.issue.removesuffix(suffix).rstrip(".; ")
            if head:
                return head + "."
    return finding.issue


def concise_notes(notes: tuple[str, ...]) -> tuple[str, ...]:
    generic = "Topology edges express possible dependencies; execution conditions and request-level chains are unknown."
    result = []
    for note in notes:
        if note == generic:
            continue
        if (
            note
            == "Kafka edges match declared broker/topic bindings; delivery, consumer-group routing and messaging payload compatibility are not inferred."
        ):
            note = "Kafka edges match declared broker/topic bindings."
        for suffix in (
            "; source declaration only, runtime behavior unverified.",
            "; endpoint correctness and runtime health are unverified.",
        ):
            if note.endswith(suffix):
                note = note.removesuffix(suffix) + "."
        result.append(note)
    return tuple(result)


_BUF_GUIDANCE = (
    " See https://developers.google.com/protocol-buffers/docs/proto3#updating"
    " for wire compatibility rules and"
    " https://developers.google.com/protocol-buffers/docs/proto3#json"
    " for JSON compatibility rules."
)
_QUOTED_VALUES = re.compile(r'"[^"\n]+"|(?<!\w)\'[^\'\n]+\'')


def _quoted_fragments(text: str) -> tuple[ReportFragment, ...]:
    """Style quoted text only; never turn message tokens into identities or facts."""
    parts: list[ReportFragment] = []
    cursor = 0
    for match in _QUOTED_VALUES.finditer(text):
        start, end = match.start() + 1, match.end() - 1
        parts.extend((ReportFragment(text[cursor:start]), ReportFragment(text[start:end], True)))
        cursor = end
    parts.append(ReportFragment(text[cursor:]))
    return tuple(parts)


def finding_message(
    finding: Violation, *, detailed: bool = False, raw: bool = False
) -> tuple[ReportFragment, ...]:
    """Show typed comparison facts; retain original wording when evidence is missing."""
    response = finding.presentation.response if finding.presentation else None
    if response is not None and all(
        value.strip()
        for value in (
            response.status,
            response.media,
            response.producer,
            response.producer_type,
            response.consumer,
            response.consumer_type,
        )
    ):
        return (
            ReportFragment(
                f"HTTP {response.status} ({response.media}): {response.producer} declares "
            ),
            ReportFragment(response.producer_type, emphasis=True),
            ReportFragment(f"; {response.consumer} expects "),
            ReportFragment(response.consumer_type, emphasis=True),
            ReportFragment("."),
        )
    text = finding.issue if raw else concise_issue(finding)
    parts = finding.presentation.message if finding.presentation else ()
    if parts and "".join(part.text for part in parts) == text:
        return parts
    if finding.rule_id and finding.rule_id.startswith("maze:buf-"):
        if not detailed:
            text = text.removesuffix(_BUF_GUIDANCE).removeprefix("gRPC schema mismatch: ")
        return _quoted_fragments(text)
    return (ReportFragment(text),)


def finding_sources(finding: Violation) -> tuple[SourceExcerpt, ...]:
    if finding.presentation and finding.presentation.sources:
        return finding.presentation.sources
    if finding.line_number < 1:
        return ()
    content = finding.line_content
    if not content.strip() or content == "Code snippet unavailable":
        return ()
    return (SourceExcerpt(finding.file, finding.line_number, content),)


@dataclass(frozen=True, slots=True)
class SourceFrame:
    file: str
    label: str
    sources: tuple[SourceExcerpt, ...]
    omitted_lines: int = 0


def source_frames(sources: tuple[SourceExcerpt, ...]) -> tuple[SourceFrame, ...]:
    """Combine declarations in one file/owner frame without changing issue grouping."""
    frames: dict[tuple[str, str], list[SourceExcerpt]] = {}
    for source in sorted(
        set(sources), key=lambda s: (s.file, s.line, s.label, s.content, s.highlight_line or 0)
    ):
        frames.setdefault((source.file, source.label), []).append(source)
    return tuple(
        SourceFrame(file, label, tuple(excerpts)) for (file, label), excerpts in frames.items()
    )
