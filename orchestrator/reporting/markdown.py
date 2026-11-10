"""Native Markdown review reports using retained source locations and evidence."""

import html
import re
from dataclasses import dataclass
from pathlib import Path

from orchestrator.core.results import AnalysisReport, Violation
from orchestrator.core.rules import rule_definition
from orchestrator.reporting.explanations import (
    COVERAGE_LABELS,
    COVERAGE_REVIEW,
    ENDPOINT_REVIEW_NOTE,
    finding_scope,
)
from orchestrator.reporting.grouping import ReportView, overview_category
from orchestrator.reporting.snippets import finding_message
from orchestrator.reporting.view_model import (
    OVERVIEW_SECTIONS,
    SEVERITY_HEADINGS,
    GroupReview,
    ReportViewModel,
    report_view,
)


def prose(text: str) -> str:
    """Keep repository/tool text from becoming Markdown or HTML structure."""
    return re.sub(r"([\\`*_{}\[\]()#+|>~])", r"\\\1", html.escape(text, quote=False)).replace(
        "\n", " "
    )


def code(text: str) -> str:
    fence = "`" * max(1, max((len(m[0]) + 1 for m in re.finditer(r"`+", text)), default=1))
    return f"{fence} {text.replace(chr(10), ' ')} {fence}"


def fenced(text: str) -> str:
    fence = "`" * max(3, max((len(m[0]) + 1 for m in re.finditer(r"`+", text)), default=3))
    return f"{fence}text\n{text}\n{fence}\n"


@dataclass(frozen=True, slots=True)
class MarkdownReporter:
    source_root: Path | None = None

    def _location(self, file: str, line: int = 0) -> str:
        path = Path(file)
        if self.source_root is not None and path.is_absolute():
            try:
                file = path.relative_to(self.source_root).as_posix()
            except ValueError:
                pass
        return code(file + (f":{line}" if line else ""))

    def _finding(self, finding: Violation, check: str, *, debug: bool) -> str:
        result = f"- **{finding.severity.value}:** {prose(finding.issue)}\n"
        scope = finding_scope(finding, check)
        result += (
            f"  - Scope: {prose(scope)}\n"
            if scope
            else f"  - Location: {self._location(finding.file, finding.line_number)}\n"
        )
        result += f"  - Rule: {code(finding.rule_id or check)}\n"
        for detail in finding.details:
            result += f"  - {prose(detail)}\n"
        if finding.line_content:
            result += (
                "\n"
                + "\n".join("  " + line for line in fenced(finding.line_content).splitlines())
                + "\n"
            )
        if debug and finding.tool_message:
            result += (
                "\n  Original analyzer message:\n\n"
                + "\n".join("  " + line for line in fenced(finding.tool_message).splitlines())
                + "\n"
            )
        return result + "\n"

    def render(
        self,
        report: AnalysisReport,
        view: ReportView = ReportView.OVERVIEW,
        *,
        include_outcome: bool = True,
        include_failures: bool = True,
    ) -> str:
        model = report_view(report, view)
        summary = model.summary
        state = (
            "Unavailable"
            if not report.results
            else "Incomplete"
            if any(r.failure_reason is not None for r in report.results)
            else "Completed"
        )
        result = f"Run: **{state}**\n\n" if include_outcome else ""
        if include_outcome:
            complete = bool(report.results) and not any(
                r.coverage or r.skipped_reason or r.failure_reason for r in report.results
            )
            result += f"Coverage: **{'No recorded gaps' if complete else 'Partial'}**.\n\n"
        if not model.detailed and include_failures:
            result += self._render_failures(report)
        result += f"{prose(summary.counts)}\n\n"
        detailed = model.detailed
        if detailed:
            result += f"{prose(summary.limitations)}\n\n{prose(summary.policy)}\n\n"
        elif summary.brief_limitations:
            result += f"{prose(summary.brief_limitations)}\n\n"
        if model.scope is not None:
            result += f"Scope: {model.scope}.\n\n"
        if detailed:
            result += self._render_limits(model)
        if report.notes and detailed:
            result += (
                "### Analysis notes\n\n"
                + "\n".join(f"- {prose(note)}" for note in report.notes)
                + "\n\n"
            )
        if not model.groups:
            result += "No findings in the analyzed scope. This does not prove application correctness.\n\n"
        if not detailed:
            for section in OVERVIEW_SECTIONS:
                reviews = tuple(r for r in model.groups if overview_category(r.group) == section)
                if not reviews:
                    continue
                result += f"### {section}\n\n"
                if section == "Destination inventory":
                    result += prose(ENDPOINT_REVIEW_NOTE) + "\n\n"
                shown_notes: set[str] = set()
                for review in reviews:
                    result += self._overview_group(review, shown_notes=shown_notes)
            return result + self._overview_limits(report)
        previous_severity = None
        shown_rules: set[str] = set()
        for review in model.groups:
            group = review.group
            if previous_severity != group.severity:
                previous_severity = group.severity
                heading = SEVERITY_HEADINGS[group.severity]
                result += f"### {heading}\n\n"
            result += self._render_group(
                review, view=view, detailed=detailed, shown_rules=shown_rules
            )
        if view is ReportView.DEBUG:
            result += self._render_diagnostics(model)
        return result

    def _render_failures(self, report: AnalysisReport) -> str:
        failures: dict[str, list[str]] = {}
        for check in report.results:
            if check.failure_reason is not None:
                failures.setdefault(check.failure_reason, []).append(check.validator_name)
        if not failures:
            return ""
        result = "### Analyzer failures\n\n"
        for reason, checks in sorted(failures.items()):
            result += (
                f"- {prose(reason)}\n  - Affected checks: {prose(', '.join(sorted(checks)))}\n"
            )
        return (
            result
            + "\nThese checks did not complete; these are tool/input failures, not application findings.\n\n"
        )

    def _overview_limits(self, report: AnalysisReport) -> str:
        reasons = {issue.reason for check in report.results for issue in check.coverage}
        skipped: dict[str, list[str]] = {}
        for check in report.results:
            if check.skipped_reason is not None:
                skipped.setdefault(check.skipped_reason, []).append(check.validator_name)
        if not (reasons or skipped):
            return ""
        result = "### Analysis limits\n\n"
        for reason in sorted(reasons):
            locations = {
                (issue.file, issue.line, issue.column)
                for check in report.results
                for issue in check.coverage
                if issue.reason is reason
            }
            result += (
                f"- {COVERAGE_LABELS[reason]} — {len(locations)} location(s); use --view debug\n"
            )
            if reason in COVERAGE_REVIEW:
                result += "  - Next: " + prose(COVERAGE_REVIEW[reason]) + "\n"
        for skipped_reason, checks in sorted(skipped.items()):
            result += (
                f"- Skipped: {prose(', '.join(sorted(checks)))}\n  - {prose(skipped_reason)}\n"
            )
        return result + "\nFull coverage evidence: --view detailed or --view debug.\n\n"

    def _overview_group(self, review: GroupReview, *, shown_notes: set[str]) -> str:
        group = review.group
        title = "".join(
            f"**{prose(part.text)}**" if part.emphasis else prose(part.text)
            for part in review.title
        )
        count = len(group.findings)
        result = f"#### {review.group_id} {group.severity.value}: {title} · {count} {'finding' if count == 1 else 'findings'}\n\n"
        for finding in review.evidence.observations[:1]:
            result += (
                "".join(
                    f"**{prose(part.text)}**" if part.emphasis else prose(part.text)
                    for part in finding_message(finding)
                )
                + "\n\n"
            )
        remaining = len(review.evidence.observations) + review.evidence.omitted_observations - 1
        if remaining > 0:
            result += f"+{remaining} more observations; --view detailed.\n\n"
        locations = tuple(dict.fromkeys((f.file, f.line_number) for f in group.findings))
        example_sites = any(e.label.startswith("Example site") for e in review.entities)
        for file, line in () if example_sites else locations[:3]:
            sample = next(f for f in group.findings if (f.file, f.line_number) == (file, line))
            scope = finding_scope(sample, group.check_id)
            result += (
                f"- Scope: {prose(scope)}\n"
                if scope
                else f"- Source: {self._location(file, line)}\n"
            )
        if len(locations) > 3 and not example_sites:
            result += f"- +{len(locations) - 3} more locations; --view detailed.\n"
        for entity in review.overview_entities:
            value = (
                f"{len(entity.items)} entries; --view detailed"
                if len(entity.items) > 4
                else entity.value
            )
            result += f"- {prose(entity.label)}: {code(value)}\n"
        if review.explanation.review:
            result += "- Review: " + prose(review.explanation.review) + "\n"
        if review.explanation.uncertainty and review.explanation.uncertainty not in shown_notes:
            shown_notes.add(review.explanation.uncertainty)
            result += "- Note: " + prose(review.explanation.uncertainty) + "\n"
        result += "- Rule: " + ", ".join(code(rule) for rule in review.rules) + "\n\n"
        return result

    def _render_limits(self, model: ReportViewModel) -> str:
        detailed = model.detailed
        result = ""
        limits = []
        for check_view in model.checks:
            check = check_view.result
            name = prose(check.validator_name)
            if check.failure_reason is not None:
                limits.append(f"- **Analyzer failure — {name}:** {prose(check.failure_reason)}\n")
            if check.skipped_reason is not None and detailed:
                limits.append(f"- **Skipped — {name}:** {prose(check.skipped_reason)}\n")
            for reason, issues in check_view.coverage:
                limits.append(f"- **Coverage limit — {name}:** {COVERAGE_LABELS[reason]}\n")
                for issue in issues:
                    limits.append(
                        f"  - {self._location(issue.file, issue.line)}: {prose(issue.detail)}\n"
                    )
        if limits:
            result += (
                ("### Analysis limits\n\n" if detailed else "### Check status\n\n")
                + "".join(limits)
                + "\n"
            )
        return result

    def _render_group(
        self, review: GroupReview, *, view: ReportView, detailed: bool, shown_rules: set[str]
    ) -> str:
        group = review.group
        result = ""
        explanation = review.explanation
        title = review.title
        formatted_title = "".join(
            f"**{prose(part.text)}**" if part.emphasis else prose(part.text) for part in title
        )
        rules = review.rules
        result += f"#### {review.group_id} {group.severity.value}: {formatted_title}\n\n"
        result += "Rules: " + ", ".join(code(rule) for rule in rules) + "\n\n"
        result += self._render_group_evidence(review, detailed=detailed)
        has_sources = review.has_sources
        result += self._render_group_entities(review, detailed=detailed)
        for file, line in (
            () if has_sources else dict.fromkeys((f.file, f.line_number) for f in group.findings)
        ):
            sample = next(f for f in group.findings if f.file == file and f.line_number == line)
            context = finding_scope(sample, group.check_id)
            if context:
                if not group.entities:
                    result += f"- Scope: {prose(context)}\n"
            else:
                result += f"- Location: {self._location(file, line)}\n"
        for rule in rules:
            definition = rule_definition(rule)
            if rule in shown_rules:
                continue
            shown_rules.add(rule)
            result += (
                "- Rule: "
                + code(rule)
                + (" — " + prose(definition.title) if definition.title else "")
                + "\n"
            )
        result += "- Help: " + prose(explanation.review or rule_definition(rules[0]).help) + "\n"
        if detailed and explanation.uncertainty:
            result += "- Note: " + prose(explanation.uncertainty) + "\n"
        if not group.entities:
            for finding in group.findings:
                result += "".join(f"- {prose(detail)}\n" for detail in finding.details)
                if finding.line_content and not has_sources:
                    result += "\n" + fenced(finding.line_content)
        result += "\n"
        if detailed:
            result += "**Individual findings**\n\n"
            result += "".join(
                self._finding(f, group.check_id, debug=view is ReportView.DEBUG)
                for f in group.findings
            )
        return result

    def _render_group_evidence(self, review: GroupReview, *, detailed: bool) -> str:
        group = review.group
        result = ""
        evidence = review.evidence
        if len(group.findings) > 1:
            result += f"{len(group.findings)} individual findings in this group.\n\n"
        has_sources = review.has_sources
        for frame in evidence.frames:
            result += (
                self._location(
                    frame.file,
                    next(
                        (s.highlight_line for s in frame.sources if s.highlight_line is not None),
                        frame.sources[0].line,
                    ),
                )
                + (f" · {prose(frame.label)}" if frame.label else "")
                + "\n\n"
            )
            numbered_lines = []
            previous_end = frame.sources[0].line - 1
            for source in frame.sources:
                if source.line > previous_end + 1:
                    numbered_lines.append("  | ...")
                numbered_lines.extend(
                    f"{source.line + offset} | {line}"
                    + ("  <--" if source.highlight_line == source.line + offset else "")
                    for offset, line in enumerate(source.content.splitlines())
                )
                previous_end = source.line + len(source.content.splitlines()) - 1
            if frame.omitted_lines:
                numbered_lines.append(
                    f"  | ... {frame.omitted_lines} more source lines; --view detailed"
                )
            result += fenced("\n".join(numbered_lines)) + "\n"
        if evidence.omitted_frames:
            result += f"Note: {evidence.omitted_frames} more source frames; --view detailed.\n\n"
        if not has_sources:
            result += "Note: Source excerpt unavailable; inspect the reported declarations.\n\n"
        for finding in evidence.observations:
            result += (
                "- "
                + "".join(
                    f"**{prose(part.text)}**" if part.emphasis else prose(part.text)
                    for part in finding_message(finding, detailed=detailed)
                )
                + "\n"
            )
        if evidence.omitted_observations:
            result += f"\nNote: {evidence.omitted_observations} more distinct observations; --view detailed.\n"
        result += "\n"
        return result

    def _render_group_entities(self, review: GroupReview, *, detailed: bool) -> str:
        group = review.group
        result = ""
        for entity in review.entities:
            # Lists with structured items support separate paths without splitting
            # prose or guessing delimiters. Baseline paths remain readable only.
            values = entity.items or (entity.value,)
            omitted_items = max(0, len(values) - 4) if not detailed else 0
            if omitted_items:
                values = values[:4]
            formatted = ", ".join(
                self._location(value)
                if entity.label
                in {
                    "Current contracts",
                    "After",
                    "Producer contracts",
                    "Contract",
                    "Reference contracts",
                    "Compared contracts",
                    "Manifest",
                }
                and not (
                    entity.label == "Reference contracts"
                    and any(
                        e.label == "Comparison" and e.value == "baseline → current"
                        for e in group.entities
                    )
                )
                and (entity.items or len(values) == 1 and ", " not in value)
                else code(value)
                for value in values
            )
            result += f"- {prose(entity.label)}: {formatted}\n"
            if omitted_items:
                result += f"  - {omitted_items} more entries; --view detailed.\n"
        return result

    def _render_diagnostics(self, model: ReportViewModel) -> str:
        result = ""
        result += "### Check diagnostics\n\n"
        for check_view in model.checks:
            check = check_view.result
            result += f"- **{check.status.value}** {prose(check.validator_name)} ({code(check.check_id or 'identity unavailable')})\n"
            for issue in check.coverage:
                result += f"  - {code(issue.reason.value)}: {self._location(issue.file, issue.line)} — {prose(issue.detail)}"
                if issue.call_name:
                    result += f"; call {code(issue.call_name)}, column {issue.column}"
                result += "\n"
            for capability in check.capabilities:
                result += f"  - {prose(capability.service)} / {code(capability.adapter)} / {code(capability.status.value)}: {prose(capability.detail)}\n"
        return result
