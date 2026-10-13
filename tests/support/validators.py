"""Validator doubles for orchestration failures and cancellation."""

import asyncio

from orchestrator.core.analysis.base_validator import BaseValidator, TargetPath
from orchestrator.core.results import ValidationResult


class StubValidator(BaseValidator):
    def __init__(self, outcome: ValidationResult | BaseException) -> None:
        self.outcome = outcome

    @property
    def name(self) -> str:
        return "Stub"

    @property
    def description(self) -> str:
        return "Test orchestration without an external process."

    async def validate(self, target_dir: TargetPath) -> ValidationResult:
        await asyncio.sleep(0)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome
