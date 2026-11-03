"""Independent pillars consume one captured application model."""

from dataclasses import dataclass, replace
from typing import Protocol

from orchestrator.core.analysis.runner import run_validators
from orchestrator.core.analysis.settings import LogicalAnalysisSettings
from orchestrator.core.application import ApplicationModel
from orchestrator.core.discovery.inventory import ModuleRole
from orchestrator.core.results import AnalysisStatus, LogicalScope
from orchestrator.logical_analysis.registry import build_validators
from orchestrator.pipeline.models import Pillar, PillarReport, PillarStatus


class Analyzer(Protocol):
    async def analyze(self, model: ApplicationModel) -> PillarReport: ...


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


@dataclass(frozen=True, slots=True)
class UnimplementedAnalyzer:
    pillar: Pillar

    def __post_init__(self) -> None:
        if self.pillar is Pillar.LOGICAL:
            raise ValueError("Logical analysis has an implementation")

    async def analyze(self, model: ApplicationModel) -> PillarReport:
        return replace(
            report_identity(model, self.pillar),
            reason="No static analyzer implemented; no score or estimate produced.",
        )


@dataclass(frozen=True, slots=True)
class LogicalAnalyzer:
    chain_length: int = 4
    hub_degree: int = 5
    include_supporting_checks: bool = False

    async def analyze(self, model: ApplicationModel) -> PillarReport:
        settings = LogicalAnalysisSettings(
            self.chain_length,
            self.hub_degree,
            LogicalScope.CORE_AND_SUPPORTING_CHECKS
            if self.include_supporting_checks
            else LogicalScope.MICROSERVICE_CORE,
        )
        validators = build_validators(
            chain_length=settings.chain_length,
            hub_degree=settings.hub_degree,
            include_supporting_checks=self.include_supporting_checks,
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


async def analyze(
    model: ApplicationModel,
    pillar: Pillar,
    chain_length: int = 4,
    hub_degree: int = 5,
    *,
    include_supporting_checks: bool = False,
) -> PillarReport:
    analyzer: Analyzer = (
        LogicalAnalyzer(chain_length, hub_degree, include_supporting_checks)
        if pillar is Pillar.LOGICAL
        else UnimplementedAnalyzer(pillar)
    )
    return await analyzer.analyze(model)
