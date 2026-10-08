"""Readable terminal diagnostics without changing analysis evidence or policy."""

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from orchestrator.core.models import AnalysisReport, AnalysisStatus, Severity, Violation


@dataclass(frozen=True, slots=True)
class TextReporter:
    use_color: bool = False
    debug: bool = False
    source_root: Path | None = None

    def _style(self, text: str, color: int) -> str:
        return (
            f"\033[{color}m{text}\033[0m"
            if self.use_color and "NO_COLOR" not in os.environ
            else text
        )

    def _location(self, file: str, line: int) -> str:
        path = Path(file)
        if self.source_root is not None and path.is_absolute():
            try:
                file = path.relative_to(self.source_root).as_posix()
            except ValueError:
                pass
        return file + (f":{line}" if line else "")

    def _detail(self, detail: str, stream: TextIO) -> None:
        # Preserve supplied labels; prose receives a label rather than an unexplained arrow.
        label, separator, value = detail.partition(": ")
        labeled = separator and label and not any(c in label for c in "{}()=;")
        print(f"  {detail if labeled else 'Note: ' + detail}", file=stream)

    def _finding(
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
    ) -> None:
        color = {Severity.ERROR: 91, Severity.WARNING: 93, Severity.INFO: 94}[severity]
        label = self._style(f"{severity.value.lower()}[{code}]", color)
        print(f"{label}: {message}", file=stream)
        if location:
            print(f"  --> {location}", file=stream)
        if scope:
            print(f"  Scope: {scope}", file=stream)
        for detail in dict.fromkeys(details):
            if detail:
                self._detail(detail, stream)
        if context.strip() and not any(
            context.strip() == detail or context.strip() == detail.partition(": ")[2]
            for detail in details
        ):
            if scope == "service topology" and " -> " in context and "\n" not in context:
                print(f"  Path: {context}", file=stream)
            elif "\n" not in context and ": " in context:
                self._detail(context, stream)
            else:
                # line_content can be source or synthetic evidence. Never invent source spans.
                print("  Context:", file=stream)
                for line in context.splitlines():
                    print(f"    {line}", file=stream)
        print(file=stream)

    def _violation(self, violation: Violation, check_id: str | None, stream: TextIO) -> None:
        scopes = {"Topology Graph": "service topology", "Multiple Services": "multiple services"}
        scope = scopes.get(violation.file) if not violation.line_number else None
        details = violation.details
        if self.debug and violation.tool_message:
            details += (f"Tool message: {violation.tool_message}",)
        self._finding(
            violation.severity,
            violation.rule_id or check_id or "analysis.finding",
            violation.issue,
            stream,
            location=None if scope else self._location(violation.file, violation.line_number),
            details=details,
            context=violation.line_content,
            scope=scope,
        )

    def render(self, report: AnalysisReport, *, stream: TextIO | None = None) -> None:
        stream = sys.stdout if stream is None else stream
        print("\n" + self._style("MAZE analysis", 1), file=stream)
        print(file=stream)
        if self.debug:
            if report.scope is not None:
                print(f"Scope: {report.scope.value}", file=stream)
            for note in report.notes:
                print(f"Note: {note}", file=stream)
            print(file=stream)
        colors = {
            AnalysisStatus.PASSED: 92,
            AnalysisStatus.WARNINGS: 93,
            AnalysisStatus.FAILED: 91,
            AnalysisStatus.INCOMPLETE: 91,
            AnalysisStatus.SKIPPED: 94,
        }
        for result in report.results:
            if self.debug:
                label = self._style(result.status.value.lower(), colors[result.status])
                print(f"{label}  {result.validator_name}", file=stream)
                if result.skipped_reason:
                    self._detail(f"Reason: {result.skipped_reason}", stream)
                print(file=stream)
            elif result.errors or result.warnings or result.failure_reason is not None:
                print(self._style(result.validator_name, 1), file=stream)
                print(file=stream)
            else:
                continue
            if result.failure_reason is not None:
                self._finding(
                    Severity.ERROR,
                    "analysis.incomplete",
                    f"Analysis incomplete: {result.failure_reason}",
                    stream,
                    details=(f"Check: {result.validator_name}",),
                )
            for severity in Severity:
                if severity is Severity.INFO and not self.debug:
                    continue
                for violation in result.by_severity(severity):
                    self._violation(violation, result.check_id, stream)
            if self.debug:
                for issue in result.coverage:
                    print(f"coverage[{issue.reason.value}]: {issue.detail}", file=stream)
                    print(f"  --> {self._location(issue.file, issue.line)}", file=stream)
                    if issue.call_name:
                        print(f"  Call: {issue.call_name} (column {issue.column})", file=stream)
                    print(file=stream)
                for capability in result.capabilities:
                    print(
                        f"capability[{capability.status.value}]: {capability.detail}", file=stream
                    )
                    print(f"  Service: {capability.service}", file=stream)
                    print(f"  Adapter: {capability.adapter}", file=stream)
                    print(file=stream)
        errors = f"{report.error_count} {'error' if report.error_count == 1 else 'errors'}"
        warnings = (
            f"{report.warning_count} {'warning' if report.warning_count == 1 else 'warnings'}"
        )
        outcome = "Analysis failed" if report.exit_code else "Analysis passed"
        color = 91 if report.exit_code else 93 if report.warning_count else 92
        print(f"{self._style(outcome, color)} · {errors} · {warnings}", file=stream)
