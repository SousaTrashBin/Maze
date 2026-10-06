"""Domain results shared by validators, orchestration and presentation."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from orchestrator.core.coverage import CoverageIssue


class Severity(StrEnum):
    ERROR = "ERROR"
    WARNING = "WARNING"
    INFO = "INFO"


class AnalysisStatus(StrEnum):
    PASSED = "PASSED"
    WARNINGS = "WARNINGS"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    INCOMPLETE = "INCOMPLETE"


@dataclass(frozen=True, slots=True, kw_only=True)
class Violation:
    severity: Severity
    file: str
    line_number: int
    line_content: str
    issue: str

    def __post_init__(self) -> None:
        if not isinstance(self.severity, Severity):
            raise TypeError("severity must be a Severity enum")
        if self.line_number < 0:
            raise ValueError("line_number cannot be negative")

    def to_dict(self) -> dict[str, Any]:
        """Serialize only at an external boundary (for example JSON output)."""
        return {
            "severity": self.severity.value,
            "file": self.file,
            "line_number": self.line_number,
            "line_content": self.line_content,
            "issue": self.issue,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class ValidationResult:
    validator_name: str
    violations: tuple[Violation, ...] = ()
    notes: tuple[str, ...] = ()
    skipped_reason: str | None = None
    failure_reason: str | None = None
    coverage: tuple[CoverageIssue, ...] = ()

    def __post_init__(self) -> None:
        if self.skipped_reason is not None and (self.violations or self.failure_reason is not None):
            raise ValueError("A skipped result cannot contain violations or a failure")
        if not isinstance(self.violations, tuple) or not all(
            isinstance(v, Violation) for v in self.violations
        ):
            raise TypeError("violations must be a tuple of Violation instances")

    @property
    def violations_count(self) -> int:
        return len(self.violations)

    @property
    def errors(self) -> tuple[Violation, ...]:
        return self.by_severity(Severity.ERROR)

    @property
    def warnings(self) -> tuple[Violation, ...]:
        return self.by_severity(Severity.WARNING)

    def by_severity(self, severity: Severity) -> tuple[Violation, ...]:
        return tuple(v for v in self.violations if v.severity is severity)

    @property
    def status(self) -> AnalysisStatus:
        if self.failure_reason is not None:
            return AnalysisStatus.INCOMPLETE
        if self.skipped_reason is not None:
            return AnalysisStatus.SKIPPED
        if self.errors:
            return AnalysisStatus.FAILED
        if self.warnings:
            return AnalysisStatus.WARNINGS
        return AnalysisStatus.PASSED

    def to_dict(self) -> dict[str, Any]:
        return {
            "validator_name": self.validator_name,
            "status": self.status.value,
            "violations_count": self.violations_count,
            "violations": [v.to_dict() for v in self.violations],
            "notes": list(self.notes),
            "skipped_reason": self.skipped_reason,
            "failure_reason": self.failure_reason,
            "coverage": [issue.to_dict() for issue in self.coverage],
        }


@dataclass(frozen=True, slots=True)
class AnalysisReport:
    results: tuple[ValidationResult, ...]

    @property
    def error_count(self) -> int:
        return sum(
            len(result.errors) + (result.failure_reason is not None) for result in self.results
        )

    @property
    def warning_count(self) -> int:
        return sum(len(result.warnings) for result in self.results)

    @property
    def exit_code(self) -> int:
        return int(self.error_count > 0)

    @property
    def notes(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(note for result in self.results for note in result.notes))
