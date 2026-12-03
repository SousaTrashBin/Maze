"""Compare captured provider contracts with an independent baseline."""

from dataclasses import replace

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.analysis.contracts import contract_facts
from orchestrator.core.application import ApplicationModel
from orchestrator.core.contracts.generation import ContractSource
from orchestrator.core.contracts.oasdiff import compare_openapi
from orchestrator.core.contracts.openapi_repository import swagger_gap
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.results import ValidationResult
from orchestrator.logical_analysis.contracts.base import ContractAnalysisValidator


class OpenApiDiffValidator(ContractAnalysisValidator):
    check_id = LogicalCheckId.OPENAPI_DIFF

    @property
    def specificity_name(self) -> str:
        return "OpenAPI Contract Diff"

    @property
    def description(self) -> str:
        return "Compare existing OpenAPI specifications without executing application builds."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        if not model.baseline_present:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="No baseline provided; compatibility was not checked.",
            )
        baseline_facts = contract_facts(model, baseline=True, prefer_declared=True)
        current_facts = contract_facts(model, prefer_declared=True)
        baseline_coverage = tuple(
            replace(issue, detail="Baseline contract: " + issue.detail)
            for issue in baseline_facts.coverage
        )
        if not baseline_facts.specs:
            # Only an unusable contract file is a failed acquisition. Swagger 2 is a known unsupported
            # format, and gaps in deriving contracts from source leave nothing to compare.
            failed = any(
                issue.file.lower().endswith((".json", ".yaml", ".yml"))
                and issue != swagger_gap(issue.file)
                for issue in baseline_facts.coverage
            )
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                failure_reason="No owned baseline OpenAPI specifications could be compared."
                if failed
                else None,
                skipped_reason=None
                if failed
                else "Baseline has no supported OpenAPI 3 specs; compatibility was not checked."
                if baseline_coverage
                else "Baseline checkout has no existing OpenAPI specs; compatibility was not checked.",
                coverage=(*baseline_coverage, *current_facts.coverage),
            )
        declared_services = {document.service for document in model.contracts}
        independent = baseline_facts.specs.keys() <= declared_services and all(
            selection.source is ContractSource.DECLARED
            for selection in (*baseline_facts.selections, *current_facts.selections)
        )
        supplemental = (
            (CoverageIssue(CoverageReason.UNSUPPORTED, ".", 0, model.provider_failure),)
            if model.provider_failure and independent
            else ()
        )
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=await compare_openapi(
                baseline_facts.specs,
                current_facts.specs,
                baseline_paths=baseline_facts.paths,
                current_paths=current_facts.paths,
                consumer_operations=model.rest.operations,
            ),
            coverage=(
                *baseline_coverage,
                *current_facts.coverage,
                *model.rest.coverage,
                *supplemental,
            ),
            failure_reason=model.provider_failure if not independent else None,
            notes=(
                "Compared local contracts with pinned oasdiff and added supported source-operation consumer context. Actual invocation, field use and external/unsupported consumers remain unknown.",
                "Current contract evidence: "
                + ", ".join(
                    f"{s.service}={s.engine.value if s.engine else s.source.value}"
                    for s in current_facts.selections
                )
                + "; baseline evidence: "
                + ", ".join(
                    f"{s.service}={s.engine.value if s.engine else s.source.value}"
                    for s in baseline_facts.selections
                ),
            ),
        )
