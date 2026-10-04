"""Coordinate static spec loading and baseline compatibility checks."""

from pathlib import Path

from orchestrator.core.base_validator import TargetPath
from orchestrator.core.models import ValidationResult
from orchestrator.logical_analysis.contract_analysis.base_contract import ContractAnalysisValidator
from orchestrator.logical_analysis.contract_analysis.openapi_compatibility import (
    OpenApiCompatibility,
)
from orchestrator.logical_analysis.contract_analysis.openapi_specs import OpenApiSpecRepository


class OpenApiDiffValidator(ContractAnalysisValidator):
    def __init__(
        self, baseline_dir: TargetPath | None = None, generate_specs: bool = False
    ) -> None:
        self.baseline_dir = Path(baseline_dir) if baseline_dir is not None else None
        self.generate_specs = generate_specs

    @property
    def specificity_name(self) -> str:
        return "OpenAPI Contract Diff"

    @property
    def description(self) -> str:
        return "Compare existing OpenAPI specifications without executing application builds."

    async def validate(self, target_dir: TargetPath) -> ValidationResult:
        if self.generate_specs:
            raise ValueError(
                "OpenAPI generation is disabled: Maven plugins can execute target code. Supply pre-existing specifications."
            )
        if self.baseline_dir is None:
            return ValidationResult(
                validator_name=self.name,
                skipped_reason="No baseline provided; compatibility was not checked.",
            )
        if not self.baseline_dir.is_dir():
            raise ValueError("OpenAPI baseline must be an existing directory.")
        repository = OpenApiSpecRepository()
        baseline = repository.load(self.baseline_dir)
        current = repository.load(target_dir)
        if not baseline:
            raise ValueError("No OpenAPI specifications found in baseline.")
        return self.result(OpenApiCompatibility().compare(baseline, current))
