"""Select report content once; terminal and Markdown own their native formatting."""

from dataclasses import dataclass

from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.presentation import ReportEntity, ReportFragment
from orchestrator.core.results import AnalysisReport, Severity, ValidationResult
from orchestrator.reporting.evidence import ReviewEvidence, review_evidence
from orchestrator.reporting.explanations import (
    ReportSummary,
    ReviewExplanation,
    explain,
    report_summary,
    review_entities,
)
from orchestrator.reporting.grouping import IssueGroup, ReportView, issue_groups
from orchestrator.reporting.snippets import finding_message

SEVERITY_HEADINGS = {
    Severity.ERROR: "Errors — affect the exit outcome",
    Severity.WARNING: "Warnings — review concerns",
    Severity.INFO: "Information — supporting observations",
}

OVERVIEW_SECTIONS = (
    "Contract and correctness concerns",
    "Architecture and protection concerns",
    "Destination inventory",
)


@dataclass(frozen=True, slots=True)
class CheckReview:
    result: ValidationResult
    coverage: tuple[tuple[CoverageReason, tuple[CoverageIssue, ...]], ...]


@dataclass(frozen=True, slots=True)
class GroupReview:
    group: IssueGroup
    explanation: ReviewExplanation
    evidence: ReviewEvidence
    title: tuple[ReportFragment, ...]
    rules: tuple[str, ...]
    entities: tuple[ReportEntity, ...]
    group_id: str = ""

    @property
    def has_sources(self) -> bool:
        return any(frame.sources for frame in self.evidence.frames)

    @property
    def overview_entities(self) -> tuple[ReportEntity, ...]:
        """Keep contextual metadata without repeating the heading or primary sources."""
        title = "".join(part.text for part in self.title)
        locations = tuple(dict.fromkeys((f.file, f.line_number) for f in self.group.findings))
        primary = {file + (f":{line}" if line else "") for file, line in locations[:3]}
        return tuple(
            entity
            for entity in self.entities
            if not (
                entity.label == "Raw findings"
                and entity.value == str(len(self.group.findings))
                or entity.label in {"Declaration", "Diagnostic location"}
                and entity.value in primary
                or entity.label == "Destination"
                and entity.value in title
                or entity.value in {part.text for part in self.title}
            )
        )


@dataclass(frozen=True, slots=True)
class ReportViewModel:
    summary: ReportSummary
    scope: str | None
    detailed: bool
    checks: tuple[CheckReview, ...]
    groups: tuple[GroupReview, ...]


def report_view(report: AnalysisReport, view: ReportView) -> ReportViewModel:
    detailed = view is not ReportView.OVERVIEW
    groups = issue_groups(report, overview=not detailed)
    reviews = []
    for index, group in enumerate(groups, 1):
        explanation = explain(group)
        title = (
            finding_message(group.findings[0], detailed=detailed, raw=view is ReportView.DEBUG)
            if len(group.findings) == 1 and explanation.title == group.findings[0].issue
            else (ReportFragment(explanation.title),)
        )
        reviews.append(
            GroupReview(
                group,
                explanation,
                review_evidence(group, detailed=detailed),
                title,
                tuple(dict.fromkeys(f.rule_id or group.check_id for f in group.findings)),
                review_entities(group, detailed=detailed),
                f"G{index:03d}",
            )
        )
    checks = tuple(
        CheckReview(
            result,
            tuple(
                (
                    reason,
                    tuple(
                        sorted(
                            (issue for issue in result.coverage if issue.reason is reason),
                            key=lambda i: (i.file, i.line, i.column, i.detail),
                        )
                    ),
                )
                for reason in sorted({i.reason for i in result.coverage} if detailed else set())
            ),
        )
        for result in sorted(
            report.results,
            key=lambda r: (
                r.failure_reason is None,
                r.check_id or r.validator_name,
                r.validator_name,
            ),
        )
    )
    scope = (
        (
            "Microservice core and supporting declaration checks"
            if report.scope.value == "core_and_supporting_checks"
            else "Microservice core checks"
        )
        if report.scope
        else None
    )
    return ReportViewModel(
        report_summary(report, len(groups)), scope, detailed, checks, tuple(reviews)
    )
