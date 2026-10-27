"""Concurrent orchestration independent of CLI argument parsing and rendering."""

import asyncio
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from orchestrator.core.analysis.base_validator import BaseValidator, TargetPath
from orchestrator.core.analysis.cache import extraction_scope
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.analysis.context_validator import ContextValidator
from orchestrator.core.results import AnalysisReport, ValidationResult
from orchestrator.core.tooling.execution import execution_scope, timed, verify_timing_location


async def _run_validator(
    validator: BaseValidator, target_dir: TargetPath, context: AnalysisContext
) -> ValidationResult:
    try:
        if Path(target_dir).resolve() != context.target:
            raise ValueError("Analysis context belongs to a different target")
        if (
            isinstance(validator, ContextValidator)
            and getattr(validator.validate, "__func__", None) is ContextValidator.validate
        ):
            with timed(f"validator.{validator.check_id or validator.name}"):
                result = await validator.validate_context(context)
        else:
            with extraction_scope(context.legacy_cache()):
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
    validators: Sequence[BaseValidator],
    target_dir: TargetPath,
    *,
    context: AnalysisContext | None = None,
) -> AnalysisReport:
    context = context if context is not None else AnalysisContext.for_target(target_dir)
    verify_timing_location(context.target)
    with execution_scope(context.cache.execution):
        results = await asyncio.gather(
            *(_run_validator(validator, target_dir, context) for validator in validators)
        )
    return AnalysisReport(tuple(results))
