"""Explicit limits of static evidence, separate from detector violations."""

from dataclasses import dataclass
from enum import StrEnum

from orchestrator.core.diagnostics import normalize_message


class CoverageReason(StrEnum):
    UNSUPPORTED = "UNSUPPORTED"
    UNSUPPORTED_SOURCE = "UNSUPPORTED_SOURCE"
    DYNAMIC_DESTINATION = "DYNAMIC_DESTINATION"
    MISSING_CONTRACT = "MISSING_CONTRACT"
    MISSING_GENERATION_INPUT = "MISSING_GENERATION_INPUT"
    AMBIGUOUS_SERVICE = "AMBIGUOUS_SERVICE"
    UNKNOWN_SCHEMA = "UNKNOWN_SCHEMA"


@dataclass(frozen=True, slots=True)
class CoverageIssue:
    reason: CoverageReason
    file: str
    line: int
    detail: str
    column: int = 0
    call_name: str | None = None

    def __post_init__(self) -> None:
        if type(self.column) is not int or self.column < 0:
            raise ValueError("Coverage column must be a non-negative integer")
        if self.call_name is not None and (
            not isinstance(self.call_name, str) or not self.call_name or self.column < 1
        ):
            raise ValueError("Call coverage requires a name and positive source column")
        if self.column and self.call_name is None:
            raise ValueError("Coverage column requires a call identity")
        object.__setattr__(self, "detail", normalize_message(self.detail))

    def to_dict(self) -> dict[str, str | int]:
        result: dict[str, str | int] = {
            "reason": self.reason.value,
            "file": self.file,
            "line": self.line,
            "detail": self.detail,
        }
        if self.call_name is not None:
            result.update(column=self.column, call_name=self.call_name)
        return result
