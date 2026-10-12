from dataclasses import replace
from pathlib import Path

from orchestrator.core.base_validator import TargetPath, ValidationScope
from orchestrator.core.checks import LogicalCheckId
from orchestrator.core.models import ValidationResult
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.scanner import run_semgrep
from orchestrator.core.source import rule_path
from orchestrator.logical_analysis.infra_analysis.base_infra import InfraAnalysisValidator


class HardcodedEndpointsValidator(InfraAnalysisValidator):
    check_id = LogicalCheckId.HARDCODED_ENDPOINTS

    scope = ValidationScope.SERVICE

    @property
    def specificity_name(self) -> str:
        return "Hardcoded Endpoints"

    @property
    def description(self) -> str:
        return "Scans source and configuration for hardcoded IP addresses or localhost."

    async def validate(self, target_dir: TargetPath) -> ValidationResult:
        scan = await run_semgrep(target_dir, rule_path("infra-rules.yml"))
        target = Path(target_dir).resolve()
        findings = []
        for finding in scan.findings:
            violation = finding.to_violation()
            relative = (
                finding.path.relative_to(target).as_posix()
                if finding.path.is_relative_to(target)
                else finding.path.as_posix()
            )
            findings.append(
                replace(
                    violation,
                    presentation=FindingPresentation(
                        identity=None,
                        sources=violation.presentation.sources if violation.presentation else (),
                        title=violation.issue or "Hardcoded endpoint finding",
                        category=violation.rule_id or self.check_id,
                        entities=(
                            ReportEntity("Source", f"{relative}:{finding.line}"),
                            ReportEntity("Literal source evidence", violation.line_content),
                        ),
                    ),
                )
            )
        return self.result(findings)
