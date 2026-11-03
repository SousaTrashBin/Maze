"""Complete typed pillar sets for policy and presentation tests."""

from orchestrator.core.analysis.checks import required_check_ids
from orchestrator.core.analysis.settings import LogicalAnalysisSettings
from orchestrator.core.results import AnalysisReport, ValidationResult
from orchestrator.pipeline.models import Pillar, PillarReport, PillarStatus


def reports(*, finding=None, failure=None, skip=None, settings=None):
    settings = settings or LogicalAnalysisSettings()
    checks = tuple(
        ValidationResult(
            validator_name=check.value,
            check_id=check,
            violations=(finding,) if finding and i == 0 else (),
            failure_reason=failure if i == 0 else None,
            skipped_reason=skip if i == 0 else None,
        )
        for i, check in enumerate(sorted(required_check_ids(settings.scope)))
    )
    analysis = AnalysisReport(checks, settings.scope)
    status = (
        PillarStatus.INCOMPLETE
        if failure
        else PillarStatus.FAILED
        if analysis.error_count
        else PillarStatus.PASSED
    )
    return tuple(
        PillarReport(
            pillar,
            status if pillar is Pillar.LOGICAL else PillarStatus.NOT_IMPLEMENTED,
            "captured-source",
            "rules",
            analysis=analysis if pillar is Pillar.LOGICAL else None,
            analysis_settings=settings if pillar is Pillar.LOGICAL else None,
            reason=None if pillar is Pillar.LOGICAL else "No analyzer implemented.",
        )
        for pillar in Pillar
    )
