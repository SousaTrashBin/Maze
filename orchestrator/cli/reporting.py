"""Readable terminal diagnostics without changing analysis evidence or policy."""

import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from rich.console import Console
from rich.rule import Rule
from rich.syntax import Syntax
from rich.text import Text

from orchestrator.cli.explanations import (
    COVERAGE_LABELS,
    explain,
    finding_scope,
    report_summary,
    review_entities,
    review_observations,
)
from orchestrator.cli.groups import ReportView, issue_groups
from orchestrator.cli.snippets import SourceFrame, finding_message, finding_sources, source_frames
from orchestrator.core.diagnostics import normalize_message
from orchestrator.core.models import AnalysisReport, Severity, Violation
from orchestrator.core.presentation import ReportFragment


@dataclass(frozen=True, slots=True)
class TextReporter:
    use_color: bool = False
    debug: bool = False
    source_root: Path | None = None
    view: ReportView = ReportView.OVERVIEW
    width: int | None = None
    heading: str = "MAZE analysis"
    outcome: str | None = None

    @property
    def is_debug(self) -> bool:
        return self.debug or self.view is ReportView.DEBUG

    def _console(self, stream: TextIO) -> Console:
        color = self.use_color and "NO_COLOR" not in os.environ
        return Console(
            file=stream,
            width=max(40, self.width or shutil.get_terminal_size((88, 24)).columns),
            height=24,  # Keep explicit width authoritative even when TERM=dumb.
            force_terminal=color,
            color_system="standard" if color else None,
            no_color=not color,
            force_jupyter=False,
            markup=False,
            highlight=False,
            emoji=False,
        )

    def _rule(self, title: str, stream: TextIO, *, style: str = "bold") -> None:
        self._console(stream).print(Rule(Text(title, style=style), align="left", style="dim"))

    def _location(self, file: str, line: int) -> str:
        path = Path(file)
        if self.source_root is not None and path.is_absolute():
            try:
                file = path.relative_to(self.source_root).as_posix()
            except ValueError:
                pass
        return file + (f":{line}" if line else "")

    def _line(self, text: str | Text, stream: TextIO, *, indent: str = "", style: str = "") -> None:
        console = self._console(stream)
        value = Text(text, style=style) if isinstance(text, str) else text
        # Rich measures display cells and wraps styled text without treating source
        # strings as markup. Continuations retain the evidence spine, not bullets.
        continuation = (
            " " * (indent.index("│")) + "│ "
            if "│" in indent
            else " " * (len(indent) if indent else 2)
        )
        for paragraph in value.split("\n", allow_blank=True):
            for index, line in enumerate(
                paragraph.wrap(
                    console,
                    console.width - max(len(indent), len(continuation)),
                    overflow="fold",
                    no_wrap=False,
                )
            ):
                line.rstrip()
                prefix = indent if index == 0 else continuation
                console.print(Text.assemble(Text(prefix, style="dim"), line), overflow="fold")

    def _snippet(self, frame: SourceFrame, stream: TextIO) -> None:
        source = frame.sources[0]
        self._line(
            f"╭─ {self._location(source.file, source.line)}"
            + (f" · {source.label}" if source.label else ""),
            stream,
            indent="  ",
            style="cyan",
        )
        lexer = {
            ".java": "java",
            ".proto": "protobuf",
            ".yaml": "yaml",
            ".yml": "yaml",
            ".json": "json",
            ".xml": "xml",
            ".py": "python",
            ".properties": "ini",
        }.get(Path(source.file).suffix, "text")
        digits = len(str(max(s.line + len(s.content.splitlines()) - 1 for s in frame.sources)))
        previous_end = source.line - 1
        for excerpt in frame.sources:
            if excerpt.line > previous_end + 1:
                self._line("...", stream, indent=" " * (digits + 3) + "│ ", style="dim")
            lines = excerpt.content.splitlines()
            for offset, content in enumerate(lines):
                highlighted = Syntax(
                    content, lexer, theme="ansi_dark", background_color="default"
                ).highlight(content)
                if highlighted.plain.endswith("\n"):
                    highlighted.right_crop(1)
                self._line(highlighted, stream, indent=f"  {excerpt.line + offset:>{digits}} │ ")
            previous_end = excerpt.line + len(lines) - 1
        self._line("╰─", stream, indent="  ", style="cyan")

    def _detail(self, detail: str, stream: TextIO, *, indent: str = "  ") -> None:
        # Preserve supplied labels; prose receives a label rather than an unexplained arrow.
        detail = normalize_message(detail)
        label, separator, value = detail.partition(": ")
        labeled = separator and label and not any(c in label for c in "{}()=;")
        label, value = (label, value) if labeled else ("Note", detail)
        colors = {
            "Location": "cyan",
            "Rule": "dim",
            "extra": "dim",
            "Note": "dim",
        }
        body = Text.assemble((label + ": ", "bold " + colors.get(label, "")), value)
        self._line(body, stream, indent=indent)

    def diagnostic(
        self,
        severity: Severity,
        code: str,
        message: str,
        stream: TextIO,
        *,
        location: str | None = None,
        details: tuple[str, ...] = (),
        context: str = "",
        scope: str | None = None,
        kind: str | None = None,
        source_context: bool = False,
        code_label: str = "rule",
    ) -> None:
        """Render findings and command failures with the same message-first layout."""
        color = {
            Severity.ERROR: "bright_red",
            Severity.WARNING: "bright_yellow",
            Severity.INFO: "bright_cyan",
        }[severity]
        label = kind or severity.value.lower()
        self._line(
            Text.assemble((label + ": ", "bold " + color), normalize_message(message)), stream
        )
        if location:
            self._line(f"--> {location}", stream, indent="  ")
        if context.strip() and not any(
            context.strip() == detail or context.strip() == detail.partition(": ")[2]
            for detail in details
        ):
            if scope == "service topology" and " -> " in context and "\n" not in context:
                self._detail(f"Path: {context}", stream)
            elif not source_context and "\n" not in context and ": " in context:
                self._detail(context, stream)
            else:
                # line_content can be source or synthetic evidence. Never invent source spans.
                self._line(context, stream, indent="  │ ")
        self._detail(f"{code_label}: {code}", stream)
        if scope:
            self._detail(f"Scope: {scope}", stream)
        for detail in dict.fromkeys(details):
            if detail:
                self._detail(detail, stream)
        print(file=stream)

    def _violation(self, violation: Violation, check_id: str | None, stream: TextIO) -> None:
        scope = finding_scope(violation, check_id or "")
        details = violation.details
        if self.is_debug and violation.tool_message:
            details += (f"Tool message: {violation.tool_message}",)
        sources = finding_sources(violation)
        self.diagnostic(
            violation.severity,
            violation.rule_id or check_id or "analysis.finding",
            violation.issue,
            stream,
            location=None if scope else self._location(violation.file, violation.line_number),
            details=details,
            context=violation.line_content if not sources else "",
            scope=scope,
            source_context=violation.line_number > 0,
        )
        for frame in source_frames(sources):
            self._snippet(frame, stream)

    def render_unimplemented(
        self, outcome: str, reason: str, *, stream: TextIO | None = None
    ) -> None:
        stream = sys.stdout if stream is None else stream
        self._rule(self.heading, stream)
        self._line(outcome, stream, style="bold yellow")
        self._line(reason, stream)
        self._line("Analysis completeness: unimplemented; metrics: null.", stream, style="dim")

    def render(self, report: AnalysisReport, *, stream: TextIO | None = None) -> None:
        stream = sys.stdout if stream is None else stream
        groups = issue_groups(report)
        detailed = self.is_debug or self.view is ReportView.DETAILED
        summary = report_summary(report, len(groups))
        self._rule(self.heading, stream)
        color = (
            "bright_red"
            if report.exit_code
            else "bright_yellow"
            if report.warning_count
            else "bright_green"
        )
        self._line(self.outcome or summary.outcome, stream, style="bold " + color)
        self._line(summary.counts, stream)
        if detailed:
            self._line(summary.limitations, stream)
            self._line(summary.policy, stream, style="dim")
        elif summary.brief_limitations:
            self._line(summary.brief_limitations, stream, style="dim")
        if report.scope is not None:
            self._detail(
                "Scope: "
                + (
                    "Microservice core and supporting declaration checks"
                    if report.scope.value == "core_and_supporting_checks"
                    else "Microservice core checks"
                ),
                stream,
            )
        limits = any(
            r.coverage or r.skipped_reason is not None or r.failure_reason is not None
            for r in report.results
        )
        if limits and detailed:
            print(file=stream)
            self._line("Analysis limits", stream, style="bold yellow")
        for result in sorted(
            report.results, key=lambda r: (r.check_id or r.validator_name, r.validator_name)
        ):
            if result.failure_reason is not None:
                self._line(
                    f"Analyzer failure: {result.validator_name} — {result.failure_reason}",
                    stream,
                    style="bright_red",
                )
                if detailed:
                    self._detail(
                        "Impact: This check did not complete; this is not a defect finding in the application.",
                        stream,
                    )
            if result.skipped_reason is not None and detailed:
                self._line(f"Skipped: {result.validator_name} — {result.skipped_reason}", stream)
            for reason in sorted(
                {issue.reason for issue in result.coverage} if detailed else set()
            ):
                issues = sorted(
                    (issue for issue in result.coverage if issue.reason is reason),
                    key=lambda i: (i.file, i.line, i.column, i.detail),
                )
                self._line(
                    f"Coverage limit: {result.validator_name} — {COVERAGE_LABELS[reason]}", stream
                )
                visible = issues
                for issue in visible:
                    self._detail(
                        f"{self._location(issue.file, issue.line)}: {issue.detail}", stream
                    )
        if report.notes and detailed:
            print(file=stream)
            self._line("Analysis notes", stream, style="bold")
            for note in report.notes:
                self._line(note, stream, indent="  ")
        if self.is_debug:
            print(file=stream)
            self._rule("Check diagnostics", stream)
            for result in sorted(
                report.results, key=lambda r: (r.check_id or r.validator_name, r.validator_name)
            ):
                print(f"{result.status.value.lower()}  {result.validator_name}", file=stream)
                if result.check_id:
                    self._detail(f"Check: {result.check_id}", stream)
                for issue in sorted(
                    result.coverage, key=lambda i: (i.file, i.line, i.column, i.reason, i.detail)
                ):
                    self.diagnostic(
                        Severity.INFO,
                        issue.reason.value,
                        issue.detail,
                        stream,
                        kind="coverage",
                        code_label="Reason",
                        location=self._location(issue.file, issue.line),
                        details=(f"Call: {issue.call_name} (column {issue.column})",)
                        if issue.call_name
                        else (),
                    )
                for capability in sorted(
                    result.capabilities, key=lambda c: (c.service, c.adapter, c.status)
                ):
                    self.diagnostic(
                        Severity.INFO,
                        capability.status.value,
                        capability.detail,
                        stream,
                        kind="capability",
                        code_label="Status",
                        details=(
                            f"Service: {capability.service}",
                            f"Adapter: {capability.adapter}",
                        ),
                    )
        if not groups:
            self._line(
                "No findings in the analyzed scope. This does not prove application correctness.",
                stream,
            )
        section = None
        for group in groups:
            if section is not group.severity:
                section = group.severity
                heading = {
                    Severity.ERROR: "Errors — affect the exit outcome",
                    Severity.WARNING: "Warnings — review concerns",
                    Severity.INFO: "Information — supporting observations",
                }[section]
                print(file=stream)
                self._line(heading, stream, style="bold")
            explanation = explain(group)
            rules = tuple(dict.fromkeys(f.rule_id or group.check_id for f in group.findings))
            color = {
                Severity.ERROR: "bright_red",
                Severity.WARNING: "bright_yellow",
                Severity.INFO: "bright_cyan",
            }[group.severity]
            title = (
                finding_message(group.findings[0], detailed=detailed)
                if len(group.findings) == 1 and explanation.title == group.findings[0].issue
                else (ReportFragment(explanation.title),)
            )
            self._line(
                Text.assemble(
                    (group.severity.value.lower() + ": ", "bold " + color),
                    *(
                        (part.text, "bold bright_red" if part.emphasis else "bold")
                        for part in title
                    ),
                ),
                stream,
            )
            sources = tuple(
                dict.fromkeys(
                    source for finding in group.findings for source in finding_sources(finding)
                )
            )
            for frame in source_frames(sources):
                self._snippet(frame, stream)
            if not sources:
                for file, line in dict.fromkeys((f.file, f.line_number) for f in group.findings):
                    sample = next(
                        f for f in group.findings if f.file == file and f.line_number == line
                    )
                    if not finding_scope(sample, group.check_id):
                        self._line(
                            f"--> {self._location(file, line)}", stream, indent="  ", style="cyan"
                        )
            # Keep the precise mismatches together, without another titled block.
            for finding in review_observations(group, detailed=detailed):
                self._line(
                    Text.assemble(
                        *(
                            (part.text, "bold bright_red" if part.emphasis else "")
                            for part in finding_message(finding, detailed=detailed)
                        )
                    ),
                    stream,
                    indent="  ",
                )
            for entity in review_entities(group, detailed=detailed):
                prefix = (
                    ""
                    if not detailed
                    and (
                        entity.label
                        in {"Contract", "Before", "After", "Cycle", "Source unavailable"}
                        or group.check_id == "contract.grpc_compatibility"
                        and entity.label in {"Reference contracts", "Compared contracts"}
                    )
                    else "extra: "
                )
                if len(entity.items) > 4:
                    self._detail(f"{prefix}{entity.label}: {len(entity.items)} entries", stream)
                    for item in entity.items:
                        self._line(item, stream, indent="    - ")
                else:
                    self._detail(f"{prefix}{entity.label}: {entity.value}", stream)
            if not group.entities:
                for finding in group.findings:
                    for detail in finding.details:
                        self._detail(f"extra: {detail}", stream)
                    if not sources and finding.line_content:
                        self._line(finding.line_content, stream, indent="  ")
            self._detail("Rule: " + ", ".join(rules), stream)
            if detailed and (group.entities or len(group.findings) > 1):
                print(file=stream)
                self._line("Individual findings", stream, indent="  ", style="bold")
                for finding in group.findings:
                    self._violation(finding, group.check_id, stream)
            elif detailed:
                # Singleton observations already appear above; only debug metadata remains.
                for finding in group.findings:
                    if self.is_debug and finding.tool_message:
                        self._detail(f"Tool message: {finding.tool_message}", stream)
            print(file=stream)
        self._line(
            "Full findings: --view detailed; analyzer diagnostics: --view debug (or --debug). JSON preserves all findings.",
            stream,
        )
