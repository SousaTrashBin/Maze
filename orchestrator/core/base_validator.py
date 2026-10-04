"""Public interface for all validation implementations."""

from abc import ABC, abstractmethod
from collections.abc import Iterable
from pathlib import Path

from orchestrator.core.models import ValidationResult, Violation

type TargetPath = str | Path


class BaseValidator(ABC):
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
            validator_name=self.name, violations=tuple(violations), notes=tuple(notes)
        )
