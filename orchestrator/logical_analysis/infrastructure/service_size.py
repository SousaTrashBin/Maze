"""Fixed MARS-inspired candidates from a completely measured Java population."""

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.application import ApplicationModel
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.logical_analysis.infrastructure.base import InfraAnalysisValidator


class ServiceSizeValidator(InfraAnalysisValidator):
    check_id = LogicalCheckId.SERVICE_SIZE
    specificity_name = "Java service size"
    description = "Review MARS-inspired relative size candidates; not architectural defects."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        facts = model.service_sizes
        if not facts:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="Java service-size inventory was not acquired or no application services apply.",
            )
        coverage = [c for f in facts for c in f.coverage]
        notes = [
            f"{f.service}: code lines={f.code_lines if f.code_lines is not None else 'unknown'}, source files={f.source_files if f.source_files is not None else 'unknown'}; inputs={', '.join(f.inputs) or 'none'}; excluded={', '.join(f.excluded) or 'none'}."
            for f in facts
        ]
        if len(facts) < 2 or any(f.code_lines is None or f.source_files is None for f in facts):
            coverage.append(
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    ".",
                    0,
                    "Relative size classification abstains: at least two completely measurable application services and a complete population are required.",
                )
            )
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                coverage=tuple(coverage),
                notes=tuple(notes),
            )
        total = sum(f.code_lines for f in facts if f.code_lines is not None)
        files = sum(f.source_files for f in facts if f.source_files is not None)
        if total == 0:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="Zero measured code lines; relative size is undefined.",
                notes=tuple(notes),
            )
        line_threshold, file_threshold = total // (2 * len(facts)), files // (2 * len(facts))
        population = ", ".join(f.service for f in facts)
        detail = f"MARS-inspired Java token measurement; population={population}; services={len(facts)}; total code lines={total}; total source files={files}; mega >39% ({39 * total}/100 lines); nano lines <floor(0.5*average)={line_threshold} AND files <floor(0.5*average)={file_threshold}. Counts differ from MARS extraction and are not interchangeable."
        notes.append(detail)
        findings = []
        for fact in facts:
            assert fact.code_lines is not None and fact.source_files is not None
            mega = fact.code_lines * 100 > 39 * total
            nano = fact.code_lines < line_threshold and fact.source_files < file_threshold
            for label, applies in (("mega", mega), ("nano", nano)):
                if applies:
                    findings.append(
                        Violation(
                            severity=Severity.WARNING,
                            rule_id=RuleId.SERVICE_SIZE,
                            file=fact.root,
                            line_number=0,
                            line_content="",
                            issue=f"{label}-service smell candidate: {fact.service}; code lines={fact.code_lines}, source files={fact.source_files}.",
                            details=(detail,),
                        )
                    )
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=tuple(findings),
            coverage=tuple(coverage),
            notes=tuple(notes),
        )
