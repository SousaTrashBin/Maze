"""Full protobuf RPC schema compatibility, separate from source-level bindings."""

from dataclasses import replace
from pathlib import Path

from orchestrator.core.base_validator import TargetPath
from orchestrator.core.buf_contracts import compare_buf, extract_buf
from orchestrator.core.cache import CURRENT_EXTRACTION
from orchestrator.core.checks import LogicalCheckId
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.models import ValidationResult
from orchestrator.core.source import source_excerpt
from orchestrator.logical_analysis.contract_analysis.base_contract import ContractAnalysisValidator


class BufCompatibilityValidator(ContractAnalysisValidator):
    check_id = LogicalCheckId.GRPC_COMPATIBILITY

    def __init__(self, baseline: Path | None = None) -> None:
        self.baseline = baseline

    @property
    def specificity_name(self) -> str:
        return "gRPC Compatibility"

    @property
    def description(self) -> str:
        return "Compare offline RPC payload descriptors with Buf WIRE_JSON rules."

    async def validate(self, target_dir: TargetPath) -> ValidationResult:
        target = Path(target_dir).resolve()
        cache = CURRENT_EXTRACTION.get()
        facts = cache.buf if cache is not None and cache.target == target else None
        if facts is None:
            facts = await extract_buf(target)
            if self.baseline is not None:
                baseline = await extract_buf(self.baseline)
                facts = replace(
                    facts,
                    baseline_images=baseline.images,
                    coverage=(*facts.coverage, *baseline.coverage),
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
                    sources=source_excerpt(target, finding.file, finding.line_number),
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
                "Buf WIRE_JSON compares replicated RPC services in both directions and baseline schemas in the old-to-new direction. No target code generation/build or endpoint calls occur.",
            ),
        )
