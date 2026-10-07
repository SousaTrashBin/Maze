"""Concurrent orchestration independent of CLI argument parsing and rendering."""

import asyncio
from collections.abc import Sequence
from dataclasses import replace

from orchestrator.core.base_validator import BaseValidator, TargetPath
from orchestrator.core.models import AnalysisReport, ValidationResult


async def _run_validator(validator: BaseValidator, target_dir: TargetPath) -> ValidationResult:
    try:
        result = await validator.validate(target_dir)
        if not isinstance(result, ValidationResult):
            raise TypeError("Validator must return ValidationResult")
        if validator.check_id is not None:
            if result.check_id not in {None, validator.check_id}:
                raise ValueError("Validator returned a different check identity")
            result = replace(result, check_id=validator.check_id)
        return result
    except Exception as exc:
        # Cancellation/interrupts inherit BaseException and must propagate.
        return ValidationResult(
            validator_name=validator.name,
            check_id=validator.check_id,
            failure_reason=f"{type(exc).__name__}: {exc}",
        )


async def run_validators(
    validators: Sequence[BaseValidator], target_dir: TargetPath
) -> AnalysisReport:
    results = await asyncio.gather(
        *(_run_validator(validator, target_dir) for validator in validators)
    )
    return AnalysisReport(tuple(results))
