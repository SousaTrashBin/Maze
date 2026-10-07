"""Explicit limits of static evidence, separate from detector violations."""

from dataclasses import dataclass
from enum import StrEnum

from orchestrator.core.diagnostics import normalize_message


class CoverageReason(StrEnum):
    UNSUPPORTED = "UNSUPPORTED"
    DYNAMIC_DESTINATION = "DYNAMIC_DESTINATION"
    MISSING_CONTRACT = "MISSING_CONTRACT"
    AMBIGUOUS_SERVICE = "AMBIGUOUS_SERVICE"
    UNKNOWN_SCHEMA = "UNKNOWN_SCHEMA"


@dataclass(frozen=True, slots=True)
class CoverageIssue:
    reason: CoverageReason
    file: str
    line: int
    detail: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "detail", normalize_message(self.detail))

    def to_dict(self) -> dict[str, str | int]:
        return {
            "reason": self.reason.value,
            "file": self.file,
            "line": self.line,
            "detail": self.detail,
        }
