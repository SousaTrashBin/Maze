"""Run checks over captured application facts, preserving failure and cancellation."""

import asyncio
from collections.abc import Sequence
from dataclasses import replace

from orchestrator.core.analysis.base_validator import BaseValidator
from orchestrator.core.application import ApplicationModel
from orchestrator.core.results import AnalysisReport, ValidationResult
from orchestrator.core.tooling.errors import ScanError, failure_reason
from orchestrator.core.tooling.execution import timed


async def _run_validator(validator: BaseValidator, model: ApplicationModel) -> ValidationResult:
    try:
        with timed(f"validator.{validator.check_id or validator.name}"):
            result = await validator.validate(model)
        if not isinstance(result, ValidationResult):
            raise ScanError("Validator must return ValidationResult")
        if validator.check_id is not None:
            if result.check_id not in {None, validator.check_id}:
                raise ScanError("Validator returned a different check identity")
            result = replace(result, check_id=validator.check_id)
        return result
    except Exception as exc:
        # Cancellation and interrupts inherit BaseException and must propagate.
        return ValidationResult(
            validator_name=validator.name,
            check_id=validator.check_id,
            failure_reason=failure_reason("Check", exc),
        )


async def run_validators(
    validators: Sequence[BaseValidator], model: ApplicationModel
) -> AnalysisReport:
    if model.extraction_failure is not None:
        return AnalysisReport(
            tuple(
                ValidationResult(
                    validator_name=validator.name,
                    check_id=validator.check_id,
                    failure_reason=model.extraction_failure,
                    coverage=model.coverage,
                )
                for validator in validators
            )
        )
    return AnalysisReport(
        tuple(await asyncio.gather(*(_run_validator(v, model) for v in validators)))
    )
