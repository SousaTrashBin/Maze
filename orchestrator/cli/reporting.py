"""Text presentation for domain results, with no analysis logic."""

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from orchestrator.core.models import AnalysisReport, AnalysisStatus, Severity


@dataclass(frozen=True, slots=True)
class TextReporter:
    use_color: bool = False

    def _style(self, text: str, color: int) -> str:
        return f"\033[{color}m{text}\033[0m" if self.use_color else text

    def render(self, report: AnalysisReport, *, stream: TextIO | None = None) -> None:
        stream = sys.stdout if stream is None else stream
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
            label = self._style(f"[{result.status.value}]", colors[result.status])
            reason = (
                result.failure_reason
                if result.failure_reason is not None
                else result.skipped_reason
            )
            suffix = f": {reason}" if reason is not None else ""
            print(f"{label} {result.validator_name}{suffix}", file=stream)
            for severity in Severity:
                for violation in result.by_severity(severity):
                    color = (
                        91
                        if severity is Severity.ERROR
                        else 93
                        if severity is Severity.WARNING
                        else 94
                    )
                    label = self._style(f"[{severity.value}]", color)
                    print(
                        f"  {label} {Path(violation.file).name}:{violation.line_number} - {violation.issue}",
                        file=stream,
                    )
                    print(f"          > {violation.line_content}", file=stream)
            if result.violations:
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
