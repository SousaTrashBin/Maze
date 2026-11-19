"""Independent pillars consume one captured application model."""

from dataclasses import dataclass, replace

from orchestrator.core.analysis.runner import run_validators
from orchestrator.core.analysis.settings import LogicalAnalysisSettings
from orchestrator.core.application import ApplicationModel
from orchestrator.core.discovery.inventory import ModuleRole
from orchestrator.core.results import AnalysisStatus, LogicalScope
from orchestrator.energy_analysis.analyzer import OperationDeltaValidator
from orchestrator.logical_analysis.registry import build_validators
from orchestrator.pipeline.models import Pillar, PillarReport, PillarStatus

UNAVAILABLE_REASON = "No static analyzer implemented; no score or estimate produced."


def report_identity(model: ApplicationModel, pillar: Pillar) -> PillarReport:
    return PillarReport(
        pillar=pillar,
        status=PillarStatus.NOT_IMPLEMENTED,
        source_fingerprint=model.source_fingerprint,
        rule_fingerprint=model.rule_fingerprint,
        baseline_fingerprint=model.baseline_fingerprint,
        source_revision=model.source_revision,
        application_inventory=tuple(
            module.root
            for module in model.application_inventory
            if module.role is ModuleRole.APPLICATION
        ),
    )


def _unavailable_report(model: ApplicationModel, pillar: Pillar) -> PillarReport:
    if pillar is not Pillar.SECURITY:
        raise ValueError(f"{pillar.value.capitalize()} analysis has an implementation")
    return replace(
        report_identity(model, pillar),
        reason=UNAVAILABLE_REASON,
    )


@dataclass(frozen=True, slots=True)
class LogicalAnalyzer:
    chain_length: int = 4
    hub_degree: int = 5

    async def analyze(self, model: ApplicationModel) -> PillarReport:
        settings = LogicalAnalysisSettings(
            self.chain_length,
            self.hub_degree,
            LogicalScope.CORE_AND_SUPPORTING_CHECKS,
        )
        validators = build_validators(
            chain_length=settings.chain_length,
            hub_degree=settings.hub_degree,
        )
        report = replace(await run_validators(validators, model), scope=settings.scope)
        incomplete = model.ingestion_failures or any(
            r.status is AnalysisStatus.INCOMPLETE for r in report.results
        )
        status = (
            PillarStatus.INCOMPLETE
            if incomplete
            else PillarStatus.FAILED
            if report.exit_code
            else PillarStatus.PASSED
        )
        return replace(
            report_identity(model, Pillar.LOGICAL),
            status=status,
            analysis=report,
            analysis_settings=settings,
            reason="; ".join(model.ingestion_failures) or None,
        )


async def _energy_report(model: ApplicationModel) -> PillarReport:
    """Report-only static work deltas; never FAILED, so energy cannot block a change."""
    report = await run_validators((OperationDeltaValidator(),), model)
    complete = not model.ingestion_failures and all(
        r.status in {AnalysisStatus.PASSED, AnalysisStatus.WARNINGS} and not r.coverage
        for r in report.results
    )
    return replace(
        report_identity(model, Pillar.ENERGY),
        status=PillarStatus.PASSED if complete else PillarStatus.INCOMPLETE,
        analysis=report,
        reason="; ".join(model.ingestion_failures)
        or next((r.skipped_reason for r in report.results if r.skipped_reason), None),
    )


async def analyze(
    model: ApplicationModel,
    pillar: Pillar,
    chain_length: int = 4,
    hub_degree: int = 5,
) -> PillarReport:
    if pillar is Pillar.LOGICAL:
        return await LogicalAnalyzer(chain_length, hub_degree).analyze(model)
    if pillar is Pillar.ENERGY:
        return await _energy_report(model)
    return _unavailable_report(model, pillar)
