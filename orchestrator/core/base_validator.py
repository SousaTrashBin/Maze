import abc
import os
from pathlib import Path
from typing import Iterable

from orchestrator.core.models import ValidationResult, Violation

type TargetPath = str | Path


class BaseValidator(abc.ABC):
    @property
    @abc.abstractmethod
    def name(self) -> str:
        """Name of the validator."""

    @property
    @abc.abstractmethod
    def description(self) -> str:
        """Description of what this validator checks."""

    @abc.abstractmethod
    async def validate(self, target_dir: str) -> dict:
        """
        Runs the validation logic asynchronously.
        Returns a dictionary containing the results (e.g., status, violations found).
        """

    def _get_files_by_extension(self, target_dir: str, extensions: tuple) -> list:
        """Helper to find files matching specific extensions in a directory."""
        matched_files = []
        for root, _, files in os.walk(target_dir):
            for file in files:
                if file.endswith(extensions):
                    matched_files.append(os.path.join(root, file))
        return matched_files

    def result(self, violations: Iterable[Violation] = (), *, notes: Iterable[str] = ()) -> ValidationResult:
        return ValidationResult(validator_name=self.name, violations=tuple(violations), notes=tuple(notes))
