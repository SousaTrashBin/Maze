"""Text presentation for domain results, with no analysis logic."""

import sys
from dataclasses import dataclass
from typing import TextIO

from orchestrator.core.models import AnalysisReport, AnalysisStatus, Severity


@dataclass(frozen=True, slots=True)
class TextReporter:
    use_color: bool = False
    debug: bool = False

    def _style(self, text: str, color: int) -> str:
        return f"\033[{color}m{text}\033[0m" if self.use_color else text

    def _finding(
        self,
        severity: Severity,
        location: str,
        message: str,
        details: tuple[str, ...],
        stream: TextIO,
    ) -> None:
        color = {Severity.ERROR: 91, Severity.WARNING: 93, Severity.INFO: 94}[severity]
        label = self._style(f"[{severity.value}]", color)
        # Leave wrapping to the terminal; embedded source newlines belong in details.
        print(f"  {label} {location} - {' '.join(message.split())}", file=stream)
        for detail in details:
            for line in detail.splitlines():
                if line.strip():
                    print(f"    > {line.strip()}", file=stream)

    def render(self, report: AnalysisReport, *, stream: TextIO | None = None) -> None:
        stream = sys.stdout if stream is None else stream
        if self.debug:
            if report.scope is not None:
                print(f"Logical scope: {report.scope.value}", file=stream)
            for note in report.notes:
                print(f"[COVERAGE] {note}", file=stream)
        print("\nValidation Report:", file=stream)
        print("-" * 50, file=stream)
        colors = {
            AnalysisStatus.PASSED: 92,
            AnalysisStatus.WARNINGS: 93,
            AnalysisStatus.FAILED: 91,
            AnalysisStatus.INCOMPLETE: 91,
            AnalysisStatus.SKIPPED: 94,
        }
        for result in report.results:
            if self.debug:
                label = self._style(f"[{result.status.value}]", colors[result.status])
                reason = (
                    result.failure_reason
                    if result.failure_reason is not None
                    else result.skipped_reason
                )
                suffix = f": {reason}" if reason is not None else ""
                print(f"{label} {result.validator_name}{suffix}", file=stream)
                for issue in result.coverage:
                    location = issue.file + (f":{issue.line}" if issue.line else "")
                    print(
                        f"  [COVERAGE:{issue.reason.value}] {location} - {issue.detail}",
                        file=stream,
                    )
            elif result.errors or result.warnings or result.failure_reason is not None:
                print(result.validator_name, file=stream)
            else:
                continue
            if result.failure_reason is not None:
                self._finding(
                    Severity.ERROR,
                    result.validator_name,
                    f"Analysis incomplete: {result.failure_reason}",
                    (),
                    stream,
                )
            for severity in Severity:
                if severity is Severity.INFO and not self.debug:
                    continue
                for violation in result.by_severity(severity):
                    location = violation.file
                    if violation.line_number:
                        location += f":{violation.line_number}"
                    message = violation.issue
                    details = violation.details or (violation.line_content,)
                    if self.debug and violation.rule_id is not None:
                        details += (f"Rule: {violation.rule_id}",)
                    if self.debug and violation.tool_message is not None:
                        details += (f"Tool message: {violation.tool_message}",)
                    self._finding(severity, location, message, details, stream)
            if result.violations or result.failure_reason is not None:
                print("-" * 50, file=stream)
        print(
            f"Summary: {report.error_count} error(s), {report.warning_count} warning(s).",
            file=stream,
        )
        print(
            "Validation failed: errors or incomplete analysis were reported."
            if report.exit_code
            else "Validation passed for the selected checks.",
            file=stream,
        )
