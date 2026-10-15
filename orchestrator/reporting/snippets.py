"""Retained source frames and diagnostic styling; no source bindings inferred from prose."""

import re
from dataclasses import dataclass

from orchestrator.core.presentation import ReportFragment, SourceExcerpt
from orchestrator.core.results import Violation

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


def finding_message(finding: Violation, *, detailed: bool = False) -> tuple[ReportFragment, ...]:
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
    parts = finding.presentation.message if finding.presentation else ()
    if parts and "".join(part.text for part in parts) == finding.issue:
        return parts
    if finding.rule_id and finding.rule_id.startswith("maze:buf-"):
        text = finding.issue
        if not detailed:
            text = text.removesuffix(_BUF_GUIDANCE).removeprefix("gRPC schema mismatch: ")
        return _quoted_fragments(text)
    return (ReportFragment(finding.issue),)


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
