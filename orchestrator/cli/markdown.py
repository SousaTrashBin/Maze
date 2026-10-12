"""Native Markdown review reports with optional verified repository source links."""

import html
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from orchestrator.cli.evidence import review_evidence
from orchestrator.cli.explanations import (
    COVERAGE_LABELS,
    explain,
    finding_scope,
    report_summary,
    review_entities,
)
from orchestrator.cli.groups import ReportView, issue_groups
from orchestrator.cli.snippets import finding_message
from orchestrator.core.models import AnalysisReport, Severity, Violation
from orchestrator.core.presentation import ReportFragment
from orchestrator.core.rules import rule_definition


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
class SourceLinks:
    repository: str
    revision: str
    prefix: str
    files: frozenset[str]

    @classmethod
    def discover(cls, source_root: Path | None, revision: str) -> "SourceLinks | None":
        """Link only a clean, tracked checkout at the report's immutable revision.

        Baseline contracts have no retained baseline revision, so are never linked
        to the current checkout. No CI environment variable supplies an assumed repo.
        """
        if source_root is None or not re.fullmatch(r"[a-fA-F0-9]{40,64}", revision):
            return None

        def git(*args: str) -> str:
            return subprocess.run(
                ["git", "-C", str(source_root), *args],
                capture_output=True,
                text=True,
                check=True,
                timeout=3,
            ).stdout.strip()

        try:
            root = Path(git("rev-parse", "--show-toplevel")).resolve()
            if git("rev-parse", "HEAD") != revision or git("status", "--porcelain", "--", "."):
                return None
            remote = git("remote", "get-url", "origin")
            match = re.fullmatch(
                r"(?:https://github\.com/|git@github\.com:)([\w.-]+/[\w.-]+?)(?:\.git)?", remote
            )
            if match is None:
                return None
            prefix = source_root.resolve().relative_to(root).as_posix()
            return cls(
                "https://github.com/" + match[1],
                revision,
                "" if prefix == "." else prefix + "/",
                frozenset(
                    git("ls-tree", "-r", "--name-only", "--full-tree", revision).splitlines()
                ),
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            return None

    def location(self, file: str, line: int = 0) -> str:
        path = self.prefix + file
        label = file + (f":{line}" if line else "")
        if path not in self.files or Path(file).is_absolute() or ".." in Path(file).parts:
            return code(label)
        url = f"{self.repository}/blob/{self.revision}/{quote(path, safe='/')}"
        return f"[{prose(label)}]({url}{f'#L{line}' if line else ''})"


@dataclass(frozen=True, slots=True)
class MarkdownReporter:
    source_root: Path | None = None
    links: SourceLinks | None = None

    def _location(self, file: str, line: int = 0) -> str:
        path = Path(file)
        if self.source_root is not None and path.is_absolute():
            try:
                file = path.relative_to(self.source_root).as_posix()
            except ValueError:
                pass
        return (
            self.links.location(file, line)
            if self.links
            else code(file + (f":{line}" if line else ""))
        )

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
    ) -> str:
        groups = issue_groups(report)
        summary = report_summary(report, len(groups))
        result = (
            f"**{summary.outcome}**\n\n" if include_outcome else ""
        ) + f"{prose(summary.counts)}\n\n"
        detailed = view is not ReportView.OVERVIEW
        if detailed:
            result += f"{prose(summary.limitations)}\n\n{prose(summary.policy)}\n\n"
        elif summary.brief_limitations:
            result += f"{prose(summary.brief_limitations)}\n\n"
        if report.scope:
            scope = (
                "Microservice core and supporting declaration checks"
                if report.scope.value == "core_and_supporting_checks"
                else "Microservice core checks"
            )
            result += f"Scope: {scope}.\n\n"
        limits = []
        detailed = view is not ReportView.OVERVIEW
        for check in sorted(
            report.results,
            key=lambda r: (
                r.failure_reason is None,
                r.check_id or r.validator_name,
                r.validator_name,
            ),
        ):
            name = prose(check.validator_name)
            if check.failure_reason is not None:
                limits.append(f"- **Analyzer failure — {name}:** {prose(check.failure_reason)}\n")
            if check.skipped_reason is not None and detailed:
                limits.append(f"- **Skipped — {name}:** {prose(check.skipped_reason)}\n")
            for reason in sorted({issue.reason for issue in check.coverage} if detailed else set()):
                issues = sorted(
                    (i for i in check.coverage if i.reason is reason),
                    key=lambda i: (i.file, i.line, i.column, i.detail),
                )
                limits.append(f"- **Coverage limit — {name}:** {COVERAGE_LABELS[reason]}\n")
                visible = issues
                for issue in visible:
                    limits.append(
                        f"  - {self._location(issue.file, issue.line)}: {prose(issue.detail)}\n"
                    )
        if limits:
            result += (
                ("### Analysis limits\n\n" if detailed else "### Check status\n\n")
                + "".join(limits)
                + "\n"
            )
        if report.notes and detailed:
            result += (
                "### Analysis notes\n\n"
                + "\n".join(f"- {prose(note)}" for note in report.notes)
                + "\n\n"
            )
        if not groups:
            result += "No findings in the analyzed scope. This does not prove application correctness.\n\n"
        section = None
        shown_rules: set[str] = set()
        for group in groups:
            if section is not group.severity:
                section = group.severity
                heading = {
                    Severity.ERROR: "Errors — affect the exit outcome",
                    Severity.WARNING: "Warnings — review concerns",
                    Severity.INFO: "Information — supporting observations",
                }[section]
                result += f"### {heading}\n\n"
            explanation = explain(group)
            title = (
                finding_message(group.findings[0], detailed=detailed)
                if len(group.findings) == 1 and explanation.title == group.findings[0].issue
                else (ReportFragment(explanation.title),)
            )
            formatted_title = "".join(
                f"**{prose(part.text)}**" if part.emphasis else prose(part.text) for part in title
            )
            rules = tuple(dict.fromkeys(f.rule_id or group.check_id for f in group.findings))
            result += f"#### {group.severity.value}: {formatted_title}\n\n"
            result += "Rules: " + ", ".join(code(rule) for rule in rules) + "\n\n"
            evidence = review_evidence(group, detailed=detailed)
            if len(group.findings) > 1:
                result += f"{len(group.findings)} individual findings in this group.\n\n"
            sources = tuple(source for frame in evidence.frames for source in frame.sources)
            for frame in evidence.frames:
                result += (
                    self._location(
                        frame.file,
                        next(
                            (
                                s.highlight_line
                                for s in frame.sources
                                if s.highlight_line is not None
                            ),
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
                result += (
                    f"Note: {evidence.omitted_frames} more source frames; --view detailed.\n\n"
                )
            if not sources:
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
            for entity in review_entities(group, detailed=detailed):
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
            for file, line in (
                () if sources else dict.fromkeys((f.file, f.line_number) for f in group.findings)
            ):
                sample = next(f for f in group.findings if f.file == file and f.line_number == line)
                context = finding_scope(sample, group.check_id)
                if context:
                    if not group.entities:
                        result += f"- Scope: {prose(context)}\n"
                else:
                    result += f"- Location: {self._location(file, line)}\n"
            rules = tuple(dict.fromkeys(f.rule_id or group.check_id for f in group.findings))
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
            result += (
                "- Help: " + prose(explanation.review or rule_definition(rules[0]).help) + "\n"
            )
            if detailed and explanation.uncertainty:
                result += "- Note: " + prose(explanation.uncertainty) + "\n"
            if not group.entities:
                for finding in group.findings:
                    result += "".join(f"- {prose(detail)}\n" for detail in finding.details)
                    if finding.line_content and not sources:
                        result += "\n" + fenced(finding.line_content)
            result += "\n"
            if detailed:
                result += "**Individual findings**\n\n"
                result += "".join(
                    self._finding(f, group.check_id, debug=view is ReportView.DEBUG)
                    for f in group.findings
                )
        if view is ReportView.DEBUG:
            result += "### Check diagnostics\n\n"
            for check in sorted(
                report.results,
                key=lambda r: (
                    r.failure_reason is None,
                    r.check_id or r.validator_name,
                    r.validator_name,
                ),
            ):
                result += f"- **{check.status.value}** {prose(check.validator_name)} ({code(check.check_id or 'identity unavailable')})\n"
                for issue in check.coverage:
                    result += f"  - {code(issue.reason.value)}: {self._location(issue.file, issue.line)} — {prose(issue.detail)}"
                    if issue.call_name:
                        result += f"; call {code(issue.call_name)}, column {issue.column}"
                    result += "\n"
                for capability in check.capabilities:
                    result += f"  - {prose(capability.service)} / {code(capability.adapter)} / {code(capability.status.value)}: {prose(capability.detail)}\n"
        return result
