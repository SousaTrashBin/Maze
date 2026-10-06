"""Text presentation for domain results, with no analysis logic."""

import re
import sys
from dataclasses import dataclass
from typing import TextIO

from orchestrator.core.models import AnalysisReport, AnalysisStatus, Severity

_BUF_DIAGNOSTIC = re.compile(
    r"^Buf (?P<rule>[A-Z_]+): (?P<message>.*?) "
    r"\((?P<reference>.*?) -> (?P<candidate>.*?); (?P<rpc>.*?)\)$"
)
_BUF_MISSING_FIELD = re.compile(
    r'Previously present field "(\d+)" with name "([^"]+)" on message "([^"]+)" '
    r'was deleted without reserving the (name|number) "[^"]+"\.'
)
_BUF_RENAMED_FIELD = re.compile(
    r'Field "(\d+)" on message "([^"]+)" changed name from "([^"]+)" to "([^"]+)"\.'
)


def _buf_message(message: str) -> str:
    """Describe replica differences without implying a historical deletion or rename."""
    if missing := _BUF_MISSING_FIELD.fullmatch(message):
        number, name, payload, reservation = missing.groups()
        return (
            f"Message {payload} is missing field {name} (#{number}) found in the reference "
            f"schema; its {reservation} is also not reserved."
        )
    if renamed := _BUF_RENAMED_FIELD.fullmatch(message):
        number, payload, old, new = renamed.groups()
        return f"Message {payload} uses field #{number} named '{new}'; the reference schema names it '{old}'."
    return message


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
                    print(
                        f"  [COVERAGE:{issue.reason.value}] {issue.file}:{issue.line} - {issue.detail}",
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
            if any(_BUF_DIAGNOSTIC.fullmatch(item.issue) for item in result.violations):
                print(
                    "  Comparing schema replicas; runtime client/server roles are unknown.",
                    file=stream,
                )
            for severity in Severity:
                if severity is Severity.INFO and not self.debug:
                    continue
                for violation in result.by_severity(severity):
                    location = violation.file
                    if violation.line_number:
                        location += f":{violation.line_number}"
                    if diagnostic := _BUF_DIAGNOSTIC.fullmatch(violation.issue):
                        message = f"gRPC schema mismatch: {_buf_message(diagnostic['message'])}"
                        details: tuple[str, ...] = (
                            f"RPC: {diagnostic['rpc']}",
                            f"Schema comparison: {diagnostic['candidate']} against reference {diagnostic['reference']}",
                        )
                        if self.debug:
                            details += (f"Rule: Buf {diagnostic['rule']}",)
                    else:
                        message = violation.issue
                        details = (violation.line_content,)
                    self._finding(severity, location, message, details, stream)
            if result.violations or result.failure_reason is not None:
                print("-" * 50, file=stream)
        print(
            f"Summary: {report.error_count} error(s), {report.warning_count} warning(s).",
            file=stream,
        )
        print(
            "CI/CD Pipeline Failed: Critical issues detected."
            if report.exit_code
            else "CI/CD Pipeline Passed.",
            file=stream,
        )
