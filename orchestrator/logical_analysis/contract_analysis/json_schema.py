from orchestrator.core.base_validator import TargetPath, ValidationScope
from orchestrator.core.models import ValidationResult
from orchestrator.core.scanner import run_semgrep
from orchestrator.core.source import rule_path
from orchestrator.logical_analysis.contract_analysis.base_contract import ContractAnalysisValidator


class JsonSchemaValidator(ContractAnalysisValidator):
    """Checks payload parameters for cascaded Bean Validation annotations."""

    scope = ValidationScope.SERVICE

    @property
    def specificity_name(self) -> str:
        return "JSON Schema Validator"

    @property
    def description(self) -> str:
        return "Checks incoming JSON payloads for structural validation at the API boundary."

    async def validate(self, target_dir: TargetPath) -> ValidationResult:
        scan = await run_semgrep(target_dir, rule_path("json-schema-rules.yml"))
        return self.result(
            finding.to_violation(relative_to=target_dir) for finding in scan.findings
        )
