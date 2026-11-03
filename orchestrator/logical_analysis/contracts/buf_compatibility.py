"""Full protobuf RPC schema compatibility, separate from source-level bindings."""

from dataclasses import replace

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.application import ApplicationModel
from orchestrator.core.contracts.buf import compare_buf
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.results import ValidationResult
from orchestrator.core.source import source_excerpt
from orchestrator.logical_analysis.contracts.base import ContractAnalysisValidator


class BufCompatibilityValidator(ContractAnalysisValidator):
    check_id = LogicalCheckId.GRPC_COMPATIBILITY

    @property
    def specificity_name(self) -> str:
        return "gRPC Compatibility"

    @property
    def description(self) -> str:
        return "Compare offline RPC method availability and Buf WIRE_JSON payload rules."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        facts = model.buf
        if model.buf_failure:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                failure_reason=model.buf_failure,
                coverage=facts.coverage,
            )
        if not facts.images and not facts.baseline_images and not facts.coverage:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="No existing protobuf contracts found.",
            )
        violations, coverage, _ = await compare_buf(facts)
        violations = tuple(
            replace(
                finding,
                presentation=replace(
                    finding.presentation,
                    sources=source_excerpt(model.source_files, finding.file, finding.line_number),
                ),
            )
            if finding.presentation is not None
            else finding
            for finding in violations
        )
        binding = CoverageIssue(
            CoverageReason.UNSUPPORTED,
            ".",
            1,
            "gRPC client/server source bindings are not inferred; replica directions check schema compatibility only.",
        )
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=violations,
            coverage=(*coverage, binding),
            notes=(
                "RPC method availability is separate from Buf WIRE_JSON payload rules. Replicas are compared in both directions; baselines in the old-to-new direction. Source caller/server roles and actual use remain unresolved. No target code generation/build or endpoint calls occur.",
            ),
        )
