"""Coordinate static spec loading and baseline compatibility checks."""

from dataclasses import replace
from pathlib import Path

from orchestrator.core.analysis.base_validator import TargetPath
from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.communication.http import RestOperation
from orchestrator.core.contracts.oasdiff import compare_openapi
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.results import ValidationResult
from orchestrator.logical_analysis.contracts.base import ContractAnalysisValidator


class OpenApiDiffValidator(ContractAnalysisValidator):
    check_id = LogicalCheckId.OPENAPI_DIFF

    def __init__(self, baseline_dir: TargetPath | None = None) -> None:
        self.baseline_dir = Path(baseline_dir) if baseline_dir is not None else None

    @property
    def specificity_name(self) -> str:
        return "OpenAPI Contract Diff"

    @property
    def description(self) -> str:
        return "Compare existing OpenAPI specifications without executing application builds."

    async def validate_context(self, context: AnalysisContext) -> ValidationResult:
        target_dir = context.target
        if self.baseline_dir is None:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="No baseline provided; compatibility was not checked.",
            )
        if not self.baseline_dir.is_dir():
            raise ValueError("OpenAPI baseline must be an existing directory.")
        baseline_facts = context.contracts(self.baseline_dir)
        baseline = baseline_facts.specs
        baseline_paths = baseline_facts.paths
        baseline_coverage = tuple(
            replace(issue, detail="Baseline contract: " + issue.detail)
            for issue in baseline_facts.coverage
        )
        current_facts = context.contracts(target_dir)
        current = current_facts.specs
        if not baseline and baseline_coverage:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                failure_reason="No owned baseline OpenAPI specifications could be compared.",
                coverage=(*baseline_coverage, *current_facts.coverage),
            )
        if not baseline:
            raise ValueError("No OpenAPI specifications found in baseline.")
        operations: tuple[RestOperation, ...] = ()
        rest_coverage: tuple[CoverageIssue, ...] = ()
        failure_reason = None
        try:
            rest = await context.rest()
            operations = rest.operations
            rest_coverage = rest.coverage
        except Exception as exc:
            # Supplemental extraction must not hide independent contract
            # diagnostics. Cancellation/interrupts are BaseException and propagate.
            failure_reason = f"Source consumer context incomplete ({type(exc).__name__}: {exc})"
            rest_coverage = (CoverageIssue(CoverageReason.UNSUPPORTED, ".", 0, failure_reason),)
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=await compare_openapi(
                baseline,
                current,
                baseline_paths=baseline_paths,
                current_paths=current_facts.paths,
                consumer_operations=operations,
            ),
            coverage=(*baseline_coverage, *current_facts.coverage, *rest_coverage),
            failure_reason=failure_reason,
            notes=(
                "Compared local contracts with pinned oasdiff and added supported source-operation consumer context. Actual invocation, field use and external/unsupported consumers remain unknown.",
            ),
        )
