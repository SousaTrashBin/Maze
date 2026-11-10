"""Report source/configuration endpoint facts extracted during ingestion."""

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.application import ApplicationModel
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.java.models import HttpReceiverKind
from orchestrator.core.results import ValidationResult
from orchestrator.logical_analysis.infrastructure.base import InfraAnalysisValidator


class HardcodedEndpointsValidator(InfraAnalysisValidator):
    check_id = LogicalCheckId.HARDCODED_ENDPOINTS

    @property
    def specificity_name(self) -> str:
        return "Hardcoded Endpoints"

    @property
    def description(self) -> str:
        return "Reports literal HTTP destination coupling and hardcoded configuration endpoints."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        gaps = [
            *model.endpoint_coverage,
            *[
                issue
                for issue in model.rest.coverage
                if issue.reason is CoverageReason.UNSUPPORTED_SOURCE
            ],
        ]
        for call in model.java.http_calls:
            if call.receiver is HttpReceiverKind.OTHER:
                continue
            if call.destinations or call.destination:
                continue
            gaps.append(
                CoverageIssue(
                    CoverageReason.DYNAMIC_DESTINATION,
                    call.file,
                    call.line,
                    "Qualified HTTP destination has unknown definitions or exceeds bounded expansion; endpoint coupling is unresolved.",
                    column=call.column,
                    call_name=call.name,
                )
            )
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=model.hardcoded_endpoints,
            coverage=tuple(gaps),
        )
