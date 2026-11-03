"""Public interface for all validation implementations."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from orchestrator.core.application import ApplicationModel
from orchestrator.core.results import ValidationResult, Violation

type TargetPath = str | Path


class BaseValidator(ABC):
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
    async def validate(self, model: ApplicationModel) -> ValidationResult:
        """Analyze captured application facts; raise on incomplete analysis."""

    def result(
        self, violations: Iterable[Violation] = (), *, notes: Iterable[str] = ()
    ) -> ValidationResult:
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=tuple(violations),
            notes=tuple(notes),
        )
