"""Report source/configuration endpoint facts extracted during ingestion."""

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.application import ApplicationModel
from orchestrator.core.results import ValidationResult
from orchestrator.logical_analysis.infrastructure.base import InfraAnalysisValidator


class HardcodedEndpointsValidator(InfraAnalysisValidator):
    check_id = LogicalCheckId.HARDCODED_ENDPOINTS

    @property
    def specificity_name(self) -> str:
        return "Hardcoded Endpoints"

    @property
    def description(self) -> str:
        return "Scans source and configuration for hardcoded IP addresses or localhost."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        return self.result(model.hardcoded_endpoints)
