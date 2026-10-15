"""Domain results shared by validators, orchestration and presentation."""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from orchestrator.core.capabilities import ExtractionCapability
from orchestrator.core.coverage import CoverageIssue
from orchestrator.core.diagnostics import normalize_message
from orchestrator.core.presentation import FindingPresentation


class Severity(StrEnum):
    """Errors violate established contracts; warnings identify risks requiring review.

    Unknown evidence belongs in coverage, and scanner failures remain incomplete.
    """

    ERROR = "ERROR"
    WARNING = "WARNING"
    INFO = "INFO"


class LogicalScope(StrEnum):
    MICROSERVICE_CORE = "microservice_core"
    CORE_AND_SUPPORTING_CHECKS = "core_and_supporting_checks"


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
    details: tuple[str, ...] = ()
    rule_id: str | None = None
    tool_message: str | None = None
    presentation: FindingPresentation | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.severity, Severity):
            raise TypeError("severity must be a Severity enum")
        if not isinstance(self.details, tuple) or not all(isinstance(d, str) for d in self.details):
            raise TypeError("details must be a tuple of strings")
        object.__setattr__(self, "issue", normalize_message(self.issue))
        object.__setattr__(self, "details", tuple(normalize_message(d) for d in self.details))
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
            "details": list(self.details),
            "rule_id": self.rule_id,
            "tool_message": self.tool_message,
            "presentation": self.presentation.to_dict() if self.presentation else None,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class ValidationResult:
    validator_name: str
    check_id: str | None = None
    violations: tuple[Violation, ...] = ()
    notes: tuple[str, ...] = ()
    skipped_reason: str | None = None
    failure_reason: str | None = None
    coverage: tuple[CoverageIssue, ...] = ()
    capabilities: tuple[ExtractionCapability, ...] = ()

    def __post_init__(self) -> None:
        if self.check_id is not None and (not isinstance(self.check_id, str) or not self.check_id):
            raise ValueError("check_id must be a non-empty string or None")
        if self.skipped_reason is not None and (self.violations or self.failure_reason is not None):
            raise ValueError("A skipped result cannot contain violations or a failure")
        if not isinstance(self.violations, tuple) or not all(
            isinstance(v, Violation) for v in self.violations
        ):
            raise TypeError("violations must be a tuple of Violation instances")

        if not isinstance(self.capabilities, tuple) or not all(
            isinstance(c, ExtractionCapability) for c in self.capabilities
        ):
            raise TypeError("capabilities must be a tuple of ExtractionCapability instances")

        object.__setattr__(self, "validator_name", normalize_message(self.validator_name))
        object.__setattr__(self, "notes", tuple(normalize_message(note) for note in self.notes))
        for field_name in ("skipped_reason", "failure_reason"):
            value = getattr(self, field_name)
            if value is not None:
                object.__setattr__(self, field_name, normalize_message(value))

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
            "check_id": self.check_id,
            "status": self.status.value,
            "violations_count": self.violations_count,
            "violations": [v.to_dict() for v in self.violations],
            "notes": list(self.notes),
            "skipped_reason": self.skipped_reason,
            "failure_reason": self.failure_reason,
            "coverage": [issue.to_dict() for issue in self.coverage],
            "capabilities": [capability.to_dict() for capability in self.capabilities],
        }


@dataclass(frozen=True, slots=True)
class AnalysisReport:
    results: tuple[ValidationResult, ...]
    scope: LogicalScope | None = None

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
