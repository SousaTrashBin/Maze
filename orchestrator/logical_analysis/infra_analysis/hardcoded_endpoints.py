from orchestrator.core.base_validator import TargetPath, ValidationScope
from orchestrator.core.checks import LogicalCheckId
from orchestrator.core.models import ValidationResult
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
        return self.result(finding.to_violation() for finding in scan.findings)
