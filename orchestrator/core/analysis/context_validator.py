"""Explicit inputs for built-in checks, with the original path-based entrypoint."""

from orchestrator.core.analysis.base_validator import BaseValidator, TargetPath
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.results import ValidationResult


class ContextValidator(BaseValidator):
    async def validate(self, target_dir: TargetPath) -> ValidationResult:
        return await self.validate_context(AnalysisContext.for_target(target_dir))

    async def validate_context(self, context: AnalysisContext) -> ValidationResult:
        """Existing subclasses may still implement only the path-based method."""
        if type(self).validate is ContextValidator.validate:
            raise NotImplementedError("Validator must implement validate or validate_context")
        return await self.validate(context.target)
