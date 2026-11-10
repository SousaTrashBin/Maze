"""Readable terminal diagnostics without changing analysis evidence or policy."""

import os
import shutil
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from rich import box
from rich.console import Console
from rich.rule import Rule
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.coverage import CoverageReason
from orchestrator.core.diagnostics import DiagnosticNotice, normalize_message
from orchestrator.core.presentation import SourceExcerpt
from orchestrator.core.results import AnalysisReport, Severity, Violation
from orchestrator.core.rules import rule_definition
from orchestrator.reporting.explanations import COVERAGE_LABELS, ENDPOINT_REVIEW_NOTE, finding_scope
from orchestrator.reporting.grouping import ReportView, overview_category
from orchestrator.reporting.safety import terminal_text
from orchestrator.reporting.snippets import (
    SourceFrame,
    finding_message,
    finding_sources,
    source_frames,
)
from orchestrator.reporting.view_model import (
    SEVERITY_HEADINGS,
    GroupReview,
    ReportViewModel,
    report_view,
)


@dataclass(frozen=True, slots=True)
class TextReporter:
    use_color: bool = False
    source_root: Path | None = None
    view: ReportView = ReportView.OVERVIEW
    width: int | None = None
    heading: str = "MAZE analysis"
    outcome: str | None = None

    @property
    def is_debug(self) -> bool:
        return self.view is ReportView.DEBUG

    def _console(self, stream: TextIO) -> Console:
        color = (
            self.use_color
            and "NO_COLOR" not in os.environ
            and (os.environ.get("TERM") != "dumb" or not stream.isatty())
        )
        return Console(
            file=stream,
            width=max(40, self.width or min(120, shutil.get_terminal_size((120, 24)).columns)),
            height=24,  # Keep explicit width authoritative even when TERM=dumb.
            force_terminal=color or stream.isatty(),
            color_system="standard" if color else None,
            no_color=not color,
            force_jupyter=False,
            markup=False,
            highlight=False,
            emoji=False,
        )

    def _ascii(self, stream: TextIO) -> bool:
        if os.environ.get("TERM") == "dumb" and stream.isatty():
            return True
        try:
            "╭─│→".encode(getattr(stream, "encoding", None) or "utf-8")
        except (UnicodeError, LookupError):
            return True
        return False

    def _rule(self, title: str, stream: TextIO, *, style: str = "bold") -> None:
        self._console(stream).print(
            Rule(
                self._cell(Text(title, style=style), stream),
                align="left",
                style="dim",
                characters="-" if self._ascii(stream) else "─",
            )
        )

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
        value = Text(text, style=style) if isinstance(text, str) else text.copy()
        safe = terminal_text(value.plain)
        if safe != value.plain:
            value = Text(safe, style=value.style)
        if self._ascii(stream):
            substitutions = str.maketrans("╭╰─│→—·", "++-|>-*")
            value.plain = (
                value.plain.translate(substitutions)
                .encode(getattr(stream, "encoding", None) or "utf-8", errors="replace")
                .decode(getattr(stream, "encoding", None) or "utf-8")
            )
            indent = indent.translate(substitutions)
        # Rich measures display cells and wraps styled text without treating source
        # strings as markup. Continuations retain the evidence spine, not bullets.
        continuation = (
            " " * (indent.index("|" if self._ascii(stream) else "│"))
            + ("| " if self._ascii(stream) else "│ ")
            if ("|" if self._ascii(stream) else "│") in indent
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
            f"╭─ {self._location(source.file, next((s.highlight_line for s in frame.sources if s.highlight_line is not None), source.line))}"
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
                if excerpt.highlight_line == excerpt.line + offset:
                    highlighted.stylize("bold")
                self._line(
                    highlighted,
                    stream,
                    indent=f"{' > ' if excerpt.highlight_line == excerpt.line + offset else '  '}{excerpt.line + offset:>{digits}} │ ",
                )
            previous_end = excerpt.line + len(lines) - 1
        if frame.omitted_lines:
            self._line(
                f"... {frame.omitted_lines} more source lines; --view detailed",
                stream,
                indent=" " * (digits + 3) + "│ ",
                style="dim",
            )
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
        sources: tuple[SourceExcerpt, ...] = (),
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
        for frame in source_frames(sources):
            self._snippet(frame, stream)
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

    def _violation(
        self,
        violation: Violation,
        check_id: str | None,
        stream: TextIO,
        *,
        include_sources: bool = True,
    ) -> None:
        scope = finding_scope(violation, check_id or "")
        details = violation.details
        if self.is_debug and violation.tool_message:
            details += (f"Tool message: {violation.tool_message}",)
        sources = finding_sources(violation) if include_sources else ()
        if not include_sources:
            details += tuple(
                "Source: " + self._location(source.file, source.highlight_line or source.line)
                for source in finding_sources(violation)
            )
        self.diagnostic(
            violation.severity,
            violation.rule_id or check_id or "analysis.finding",
            violation.issue,
            stream,
            location=None
            if scope or sources
            else self._location(violation.file, violation.line_number),
            details=details,
            context=violation.line_content if not finding_sources(violation) else "",
            scope=scope,
            source_context=violation.line_number > 0,
            sources=sources,
        )

    def render_unimplemented(
        self, outcome: str, reason: str, *, stream: TextIO | None = None
    ) -> None:
        stream = sys.stdout if stream is None else stream
        self._rule(self.heading, stream)
        self._line(outcome, stream, style="bold yellow")
        self._line(reason, stream)
        self._line("Analysis completeness: unimplemented; metrics: null.", stream, style="dim")

    def render(
        self,
        report: AnalysisReport,
        *,
        stream: TextIO | None = None,
        include_summary: bool = True,
        include_footer: bool = True,
        notices: Sequence[DiagnosticNotice] = (),
    ) -> None:
        stream = sys.stdout if stream is None else stream
        model = report_view(report, self.view)
        detailed = model.detailed
        summary = model.summary
        if not detailed:
            if include_summary:
                self._overview_summary(report, model, stream)
            self.render_notices(notices, stream)
            self._attention(report, stream)
            if report.results:
                self._overview_table(model, stream)
            if include_footer:
                self._line(
                    "Evidence: --view detailed. Coverage and tool diagnostics: --view debug.",
                    stream,
                    style="dim",
                )
            return
        if include_summary:
            self._rule(self.heading, stream)
        color = (
            "bright_red"
            if report.exit_code
            else "bright_yellow"
            if report.warning_count
            else "bright_green"
        )
        if include_summary:
            self._line(self.outcome or summary.outcome, stream, style="bold " + color)
            self._line(summary.counts, stream)
        if detailed:
            self._line(summary.limitations, stream)
            self._line(summary.policy, stream, style="dim")
        elif summary.brief_limitations:
            self._line(summary.brief_limitations, stream, style="dim")
        if model.scope is not None:
            self._detail("Scope: " + model.scope, stream)
        self.render_notices(notices, stream)
        self._render_limits(report, model, stream)
        if report.notes and detailed:
            print(file=stream)
            self._line("Analysis notes", stream, style="bold")
            for note in report.notes:
                self._line(note, stream, indent="  ")
        if self.is_debug:
            self._render_diagnostics(model, stream)
        if not model.groups:
            self._line(
                "No findings in the analyzed scope. This does not prove application correctness.",
                stream,
            )
        section = None
        shown_rules: set[str] = set()
        for review in model.groups:
            group = review.group
            if section is not group.severity:
                section = group.severity
                heading = SEVERITY_HEADINGS[section]
                print(file=stream)
                self._line(heading, stream, style="bold")
            self._render_group(review, detailed=detailed, shown_rules=shown_rules, stream=stream)
        if include_footer:
            self._line(
                "Full findings: --view detailed; analyzer diagnostics: --view debug. JSON preserves all findings.",
                stream,
            )

    def render_notices(self, notices: Sequence[DiagnosticNotice], stream: TextIO) -> None:
        groups: dict[tuple[str, str, str, bool], set[str]] = {}
        for notice in notices:
            if notice.debug_only and self.view is not ReportView.DEBUG:
                continue
            groups.setdefault(
                (notice.code, notice.message, notice.help, notice.debug_only), set()
            ).update(notice.scopes)
        if not groups:
            return
        self._line("Preparation notes", stream, style="bold yellow")
        for (code, message, help_text, _), scopes in groups.items():
            self._line(
                message + (f" — {len(scopes)} services" if scopes else ""), stream, indent="  "
            )
            if scopes:
                visible = sorted(scopes)
                if self.view is ReportView.OVERVIEW and len(visible) > 4:
                    self._line(
                        ", ".join(visible[:4]) + f" (+{len(visible) - 4} more; debug view)",
                        stream,
                        indent="    ",
                    )
                else:
                    self._line(", ".join(visible), stream, indent="    ")
            if help_text:
                self._line("Next: " + help_text, stream, indent="    ")
            if self.view is ReportView.DEBUG:
                self._line("Diagnostic: " + code, stream, indent="    ", style="dim")

    def _overview_summary(
        self, report: AnalysisReport, model: ReportViewModel, stream: TextIO
    ) -> None:
        self._rule(self.heading, stream)
        complete = bool(report.results) and not any(
            r.coverage or r.skipped_reason or r.failure_reason for r in report.results
        )
        state = (
            "Unavailable"
            if not report.results
            else "Incomplete"
            if any(r.failure_reason for r in report.results)
            else "Completed"
        )
        self._line(f"Run         {state}", stream, style="bold")
        self._line(f"Coverage    {'No recorded gaps' if complete else 'Partial'}", stream)
        if report.results:
            self._line(model.summary.counts, stream)
        else:
            self._line("Findings    Unavailable — no checks reported", stream)
        if model.scope:
            self._line("Scope       " + model.scope, stream, style="dim")

    def _attention(self, report: AnalysisReport, stream: TextIO) -> None:
        failures: dict[str, list[str]] = {}
        for result in report.results:
            if result.failure_reason:
                failures.setdefault(result.failure_reason, []).append(result.validator_name)
        reasons = {issue.reason for result in report.results for issue in result.coverage}
        skips = sum(result.skipped_reason is not None for result in report.results)
        if not (failures or reasons or skips):
            return
        self._line("Needs attention", stream, style="bold yellow")
        for message, checks in failures.items():
            self._line(message, stream, indent="  ", style="bright_red")
            self._line("Affected checks: " + ", ".join(sorted(checks)), stream, indent="    ")
        if failures:
            self._line(
                "These checks did not complete; these are tool/input failures, not application findings.",
                stream,
                indent="  ",
            )
        for reason in sorted(reasons):
            locations = {
                (i.file, i.line, i.column)
                for r in report.results
                for i in r.coverage
                if i.reason is reason
            }
            self._line(
                f"{COVERAGE_LABELS[reason]} — {len(locations)} location(s); use --view debug",
                stream,
                indent="  ",
            )
            if reason is CoverageReason.MISSING_GENERATION_INPUT:
                self._line(
                    "Next: resolve provider sources and configuration; select --deployment-context when needed.",
                    stream,
                    indent="    ",
                )
            elif reason is CoverageReason.MISSING_CONTRACT:
                self._line(
                    "Next: supply the owned provider contract or resolve provider generation inputs.",
                    stream,
                    indent="    ",
                )
        if skips:
            self._line(
                f"{skips} check(s) skipped; reasons in detailed/debug views", stream, indent="  "
            )

    def _cell(self, value: str | Text, stream: TextIO) -> Text:
        rendered = value.copy() if isinstance(value, Text) else Text(value)
        safe = terminal_text(rendered.plain)
        if safe != rendered.plain:
            rendered = Text(safe)
        if self._ascii(stream):
            rendered.plain = (
                rendered.plain.translate(str.maketrans("→—·", ">-*"))
                .encode(getattr(stream, "encoding", None) or "utf-8", errors="replace")
                .decode(getattr(stream, "encoding", None) or "utf-8")
            )
        return rendered

    def _overview_table(self, model: ReportViewModel, stream: TextIO) -> None:
        if not model.groups:
            self._line(
                "No findings in the analyzed scope; this does not prove application correctness.",
                stream,
            )
            return
        table = Table(
            box=box.ASCII if self._ascii(stream) else box.SIMPLE_HEAD, padding=(0, 1), expand=True
        )
        table.add_column(
            "ID", width=max(4, max(len(group.group_id) for group in model.groups)), no_wrap=True
        )
        table.add_column("Level", width=5, no_wrap=True)
        table.add_column("Finding", ratio=3, overflow="fold")
        if self._console(stream).width >= 80:
            table.add_column("Scope / location", ratio=2, overflow="fold")
        table.add_column("Count", justify="right", min_width=3)
        section = None
        for review in model.groups:
            group = review.group
            key = (group.severity, overview_category(group))
            if key != section:
                section = key
                heading = overview_category(group)
                if group.check_id == LogicalCheckId.HARDCODED_ENDPOINTS:
                    heading += "\n" + ENDPOINT_REVIEW_NOTE
                table.add_row(
                    "",
                    self._cell(
                        "WARN" if group.severity is Severity.WARNING else group.severity.value,
                        stream,
                    ),
                    self._cell(heading, stream),
                    *([""] if self._console(stream).width >= 80 else []),
                    "",
                    style="bold",
                )
            title = Text.assemble(
                *(
                    (terminal_text(part.text), "bold bright_red" if part.emphasis else "")
                    for part in review.title
                )
            )
            observations = review.evidence.observations
            if observations:
                title.append("\n")
                title.append_text(
                    Text.assemble(
                        *(
                            (terminal_text(part.text), "bold bright_red" if part.emphasis else "")
                            for part in finding_message(observations[0], detailed=False)
                        )
                    )
                )
            extra = len(observations) + review.evidence.omitted_observations - 1
            if extra > 0:
                title.append(f"\n(+{extra} more observations; detailed view)", style="dim")
            title.append("\n" + ", ".join(review.rules), style="dim")
            locations = tuple(
                dict.fromkeys(self._location(f.file, f.line_number) for f in group.findings)
            )
            entities = {e.label: e.value for e in group.entities}
            ambiguous = any(
                len({e.value for e in group.entities if e.label == label}) > 1
                for label in (
                    "Consumer",
                    "Producer",
                    "Service",
                    "Reference service",
                    "Compared service",
                )
            )
            scope = (
                entities.get("Consumer") or entities.get("Reference service"),
                entities.get("Producer") or entities.get("Compared service"),
            )
            location = (
                ""
                if ambiguous
                else " → ".join(s for s in scope if s) or entities.get("Service", "")
            )
            location += ("\n" if location else "") + locations[0]
            if len(locations) > 1:
                location += f" (+{len(locations) - 1} more locations)"
            compact_labels = {
                "Raw findings",
                "Source sites",
                "Destination",
                "Remaining sites",
                "Example site 1",
                "Example site 2",
                "Example site 3",
                "Starting service",
                "Total paths",
                "Example path 1",
                "Example path 2",
                "Example path 3",
                "Remaining paths",
                "Incoming degree / threshold",
                "Outgoing degree / threshold",
                "Before",
                "After",
                "Provider contracts",
                "Contract",
                "Producer contracts",
                "Baseline contracts",
                "Current contracts",
                "Reference contracts",
                "Compared contracts",
                "RPC method",
                "Witness path",
                "Path",
                "RPC service",
                "Database",
                "Artifact",
                "Services",
            }
            for entity in review.entities:
                if entity.label not in {"Total paths", "Remaining paths"} and (
                    entity.value in title.plain or entity.value in locations
                ):
                    continue
                if entity.label in compact_labels or (
                    ambiguous
                    and entity.label
                    in {"Consumer", "Producer", "Service", "Reference service", "Compared service"}
                ):
                    value = (
                        f"{len(entity.items)} entries; detailed view"
                        if len(entity.items) > 4
                        else entity.value
                    )
                    location += f"\n{entity.label}: {value}"
            for entity in group.entities:
                if entity.label == "Witness path" and entity not in review.entities:
                    location += f"\nPath: {entity.value}"
            wide = self._console(stream).width >= 80
            if not wide:
                title.append("\n" + terminal_text(location))
            cells: list[str | Text] = [
                review.group_id,
                "WARN" if group.severity is Severity.WARNING else group.severity.value,
                title,
            ]
            if wide:
                cells.append(location)
            cells.append(str(len(group.findings)))
            rendered = [self._cell(cell, stream) for cell in cells]
            rendered[1].stylize(
                {
                    Severity.ERROR: "bold bright_red",
                    Severity.WARNING: "bold bright_yellow",
                    Severity.INFO: "bright_cyan",
                }[group.severity]
            )
            table.add_row(*rendered)
        self._console(stream).print(table)

    def _render_limits(
        self, report: AnalysisReport, model: ReportViewModel, stream: TextIO
    ) -> None:
        detailed = model.detailed
        limits = any(
            r.coverage or r.skipped_reason is not None or r.failure_reason is not None
            for r in report.results
        )
        if limits and detailed:
            print(file=stream)
            self._line("Analysis limits", stream, style="bold yellow")
        for check_view in model.checks:
            result = check_view.result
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
            for reason, issues in check_view.coverage:
                self._line(
                    f"Coverage limit: {result.validator_name} — {COVERAGE_LABELS[reason]}", stream
                )
                for issue in issues:
                    self._detail(
                        f"{self._location(issue.file, issue.line)}: {issue.detail}", stream
                    )

    def _render_group(
        self, review: GroupReview, *, detailed: bool, shown_rules: set[str], stream: TextIO
    ) -> None:
        group = review.group
        explanation = review.explanation
        rules = review.rules
        color = {
            Severity.ERROR: "bright_red",
            Severity.WARNING: "bright_yellow",
            Severity.INFO: "bright_cyan",
        }[group.severity]
        title = review.title
        self._line(
            Text.assemble(
                (review.group_id + " " + group.severity.value.lower() + ": ", "bold " + color),
                ("[" + ", ".join(rules) + "] ", "dim"),
                *((part.text, "bold bright_red" if part.emphasis else "bold") for part in title),
            ),
            stream,
        )
        self._render_group_evidence(review, detailed=detailed, stream=stream)
        has_sources = review.has_sources
        for entity in review.entities:
            if len(entity.items) > 4:
                self._detail(f"{entity.label}: {len(entity.items)} entries", stream)
                for item in entity.items if detailed else entity.items[:4]:
                    self._line(item, stream, indent="    - ")
                if not detailed:
                    self._detail(
                        f"Note: {len(entity.items) - 4} more entries; --view detailed.", stream
                    )
            else:
                self._detail(f"{entity.label}: {entity.value}", stream)
        if not group.entities and not (detailed and len(group.findings) > 1):
            for finding in group.findings:
                for detail in finding.details:
                    self._detail(detail, stream)
                if not has_sources and finding.line_content:
                    self._line(finding.line_content, stream, indent="  ")
        for rule in rules:
            definition = rule_definition(rule)
            if rule in shown_rules:
                continue
            shown_rules.add(rule)
            self._detail(
                "Rule: " + rule + (" — " + definition.title if definition.title else ""), stream
            )
        help_text = explanation.review or rule_definition(rules[0]).help
        self._detail("Help: " + help_text, stream)
        if detailed and explanation.uncertainty:
            self._detail("Note: " + explanation.uncertainty, stream)
        if detailed and (group.entities or len(group.findings) > 1):
            print(file=stream)
            self._line("Individual findings", stream, indent="  ", style="bold")
            for finding in group.findings:
                self._violation(finding, group.check_id, stream, include_sources=False)
        elif detailed:
            # Singleton observations already appear above; only debug metadata remains.
            for finding in group.findings:
                if self.is_debug and finding.tool_message:
                    self._detail(f"Tool message: {finding.tool_message}", stream)
        print(file=stream)

    def _render_group_evidence(
        self, review: GroupReview, *, detailed: bool, stream: TextIO
    ) -> None:
        group = review.group
        evidence = review.evidence
        has_sources = review.has_sources
        for frame in evidence.frames:
            self._snippet(frame, stream)
        if evidence.omitted_frames:
            self._detail(
                f"Note: {evidence.omitted_frames} more source frames; --view detailed.", stream
            )
        if not has_sources:
            locations = tuple(dict.fromkeys((f.file, f.line_number) for f in group.findings))
            for file, line in locations if detailed else locations[:2]:
                sample = next(f for f in group.findings if f.file == file and f.line_number == line)
                if not finding_scope(sample, group.check_id):
                    self._line(
                        f"--> {self._location(file, line)}", stream, indent="  ", style="cyan"
                    )
            if not detailed and len(locations) > 2:
                self._detail(f"Note: {len(locations) - 2} more locations; --view detailed.", stream)
            self._detail(
                "Note: Source excerpt unavailable; inspect the reported declarations.", stream
            )
        if len(group.findings) > 1:
            self._detail(
                f"Occurrences: {len(group.findings)} findings in this investigation group",
                stream,
            )
        # Keep precise mismatches below the retained source evidence.
        for finding in evidence.observations:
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
        if evidence.omitted_observations:
            self._detail(
                f"Note: {evidence.omitted_observations} more distinct observations; --view detailed.",
                stream,
            )

    def _render_diagnostics(self, model: ReportViewModel, stream: TextIO) -> None:
        print(file=stream)
        self._rule("Check diagnostics", stream)
        for check_view in model.checks:
            result = check_view.result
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
