"""Shared bounded overview evidence; detailed views retain every observation."""

from dataclasses import dataclass, replace

from orchestrator.core.presentation import SourceExcerpt
from orchestrator.core.results import Violation
from orchestrator.reporting.explanations import review_observations
from orchestrator.reporting.grouping import IssueGroup
from orchestrator.reporting.snippets import (
    SourceFrame,
    finding_message,
    finding_sources,
    source_frames,
)


@dataclass(frozen=True, slots=True)
class ReviewEvidence:
    observations: tuple[Violation, ...]
    frames: tuple[SourceFrame, ...]
    omitted_observations: int = 0
    omitted_frames: int = 0


def review_evidence(group: IssueGroup, *, detailed: bool) -> ReviewEvidence:
    observations = review_observations(group, detailed=detailed)
    sources = tuple(source for finding in group.findings for source in finding_sources(finding))
    frames = source_frames(sources)
    if detailed:
        return ReviewEvidence(observations, frames)
    distinct: dict[tuple[tuple[str, bool], ...], Violation] = {}
    for finding in observations:
        # Deduplicate display text only within an established investigation subject.
        key = tuple((p.text, p.emphasis) for p in finding_message(finding))
        distinct.setdefault(key, finding)
    observations = tuple(distinct.values())
    # One representative per retained owner first, then other files in stable order.
    owners: dict[str, SourceFrame] = {}
    for frame in frames:
        owners.setdefault(frame.label, frame)
    ordered = tuple(owners.values()) + tuple(f for f in frames if f != owners[f.label])
    return ReviewEvidence(
        observations[:3],
        tuple(_compact_frame(frame) for frame in ordered[:2]),
        max(0, len(observations) - 3),
        max(0, len(frames) - 2),
    )


def _compact_frame(frame: SourceFrame) -> SourceFrame:
    lines: dict[tuple[int, str], SourceExcerpt] = {}
    for source in frame.sources:
        for offset, content in enumerate(source.content.splitlines()):
            number = source.line + offset
            key = (number, content)
            focus = number if source.highlight_line == number else None
            existing = lines.get(key)
            if existing is None or focus is not None:
                lines[key] = SourceExcerpt(source.file, number, content or " ", source.label, focus)
    all_lines = tuple(sorted(lines.values(), key=lambda s: (s.line, s.content)))
    # Prefer known diagnostic lines, then their nearest context. Never infer a span.
    focus_lines = [s.line for s in all_lines if s.highlight_line is not None]
    selected = sorted(
        all_lines,
        key=lambda s: (
            0 if s.highlight_line is not None else 1,
            min((abs(s.line - n) for n in focus_lines), default=0),
            s.line,
            s.content,
        ),
    )[:6]
    return replace(
        frame,
        sources=tuple(sorted(selected, key=lambda s: (s.line, s.content))),
        omitted_lines=max(0, len(all_lines) - 6),
    )
