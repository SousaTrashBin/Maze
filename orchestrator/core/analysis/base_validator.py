"""Public interface for all validation implementations."""

from abc import ABC, abstractmethod
from collections.abc import Iterable
from enum import StrEnum
from pathlib import Path

from orchestrator.core.results import ValidationResult, Violation

type TargetPath = str | Path


class ValidationScope(StrEnum):
    SERVICE = "service"
    REPOSITORY = "repository"


class BaseValidator(ABC):
    scope = ValidationScope.REPOSITORY
    check_id: str | None = None

    @property
    @abstractmethod
    def name(self) -> str:
        """Human-readable validator name."""

    @property
    @abstractmethod
    def description(self) -> str:
        """What this validator checks."""

    @abstractmethod
    async def validate(self, target_dir: TargetPath) -> ValidationResult:
        """Analyze source files; raise on incomplete analysis."""

    def result(
        self, violations: Iterable[Violation] = (), *, notes: Iterable[str] = ()
    ) -> ValidationResult:
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=tuple(violations),
            notes=tuple(notes),
        )
