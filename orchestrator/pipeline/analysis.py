"""Independent analyzers consume one preparation; cross-service context stays intact."""

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from orchestrator.core.analysis.base_validator import ValidationScope
from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.analysis.runner import run_validators
from orchestrator.core.analysis.settings import LogicalAnalysisSettings
from orchestrator.core.discovery.services import owner
from orchestrator.core.results import AnalysisReport, AnalysisStatus, LogicalScope, ValidationResult
from orchestrator.core.tooling.execution import timed, verify_timing_location
from orchestrator.core.tooling.toolchain import tool_versions
from orchestrator.logical_analysis.registry import build_validators
from orchestrator.pipeline.models import Pillar, PillarReport, PillarStatus
from orchestrator.pipeline.preparation.models import PreparedAnalysis


def scope_result(
    result: ValidationResult, prepared: PreparedAnalysis, scope: ValidationScope
) -> ValidationResult:
    if prepared.changes is None or scope is ValidationScope.REPOSITORY:
        return result
    if result.failure_reason or result.skipped_reason:
        return result
    if not prepared.affected:
        return ValidationResult(
            validator_name=result.validator_name,
            check_id=result.check_id,
            skipped_reason="No affected services; repository checks still ran.",
        )
    violations = []
    for finding in result.violations:
        path = Path(finding.file)
        if path.is_absolute() and path.is_relative_to(prepared.cache.target):
            path = path.relative_to(prepared.cache.target)
        service = owner(path.as_posix(), prepared.model.services)
        if service is None or service in prepared.affected:
            violations.append(finding)
    return replace(
        result,
        violations=tuple(violations),
        notes=(
            *result.notes,
            "Service-local findings scoped to affected services and resolved consumers.",
        ),
    )


class Analyzer(Protocol):
    """A pillar consumes prepared facts and returns one independently typed report."""

    async def analyze(self, prepared: PreparedAnalysis) -> PillarReport: ...


def report_identity(prepared: PreparedAnalysis, pillar: Pillar) -> PillarReport:
    return PillarReport(
        pillar=pillar,
        status=PillarStatus.NOT_IMPLEMENTED,
        sample=prepared.sample,
        source_revision=prepared.source_revision,
        source_fingerprint=prepared.source_fingerprint,
        rule_fingerprint=prepared.rule_fingerprint,
        baseline_fingerprint=prepared.baseline_fingerprint,
        affected_services=prepared.affected,
        preparation_fingerprint=prepared.preparation_fingerprint,
        deployment_context_name=prepared.cache.deployment_context.name
        if prepared.cache.deployment_context
        else None,
        deployment_context_fingerprint=prepared.cache.deployment_context.fingerprint
        if prepared.cache.deployment_context
        else None,
    )


@dataclass(frozen=True, slots=True)
class UnimplementedAnalyzer:
    pillar: Pillar

    def __post_init__(self) -> None:
        if self.pillar is Pillar.LOGICAL:
            raise ValueError("Logical analysis has an implementation")

    async def analyze(self, prepared: PreparedAnalysis) -> PillarReport:
        prepared.verify()
        return replace(
            report_identity(prepared, self.pillar),
            reason="No static analyzer/model implemented; no score or estimate produced.",
        )


@dataclass(frozen=True, slots=True)
class LogicalAnalyzer:
    chain_length: int = 4
    hub_degree: int = 5
    include_supporting_checks: bool = False

    async def analyze(self, prepared: PreparedAnalysis) -> PillarReport:
        prepared.verify()
        return await _analyze_logical(
            prepared, self.chain_length, self.hub_degree, self.include_supporting_checks
        )


async def _analyze_logical(
    prepared: PreparedAnalysis, chain_length: int, hub_degree: int, include_supporting_checks: bool
) -> PillarReport:
    settings = LogicalAnalysisSettings(
        chain_length,
        hub_degree,
        LogicalScope.CORE_AND_SUPPORTING_CHECKS
        if include_supporting_checks
        else LogicalScope.MICROSERVICE_CORE,
    )
    identity = report_identity(prepared, Pillar.LOGICAL)
    baseline = prepared.baseline
    baseline_note = None
    if (
        baseline is not None
        and not prepared.model.baseline_contracts
        and not prepared.model.baseline_contract_coverage
    ):
        baseline = None
        baseline_note = (
            "Baseline checkout has no existing OpenAPI specs; compatibility was not checked."
        )
    validators = build_validators(
        baseline=baseline,
        chain_length=settings.chain_length,
        hub_degree=settings.hub_degree,
        include_supporting_checks=settings.scope is LogicalScope.CORE_AND_SUPPORTING_CHECKS,
    )
    raw = await run_validators(
        validators, prepared.cache.target, context=prepared.analysis_context()
    )
    scoped_results: list[ValidationResult] = []
    for result, validator in zip(raw.results, validators, strict=True):
        scoped = scope_result(result, prepared, validator.scope)
        findings = []
        for finding in scoped.violations:
            path = Path(finding.file)
            if path.is_absolute() and path.is_relative_to(prepared.cache.target):
                finding = replace(finding, file=path.relative_to(prepared.cache.target).as_posix())
            findings.append(finding)
        scoped_results.append(replace(scoped, violations=tuple(findings)))
    versions = ", ".join(f"{name} {version}" for name, version in tool_versions())
    results = tuple(scoped_results)
    if results:
        results = (
            replace(
                results[0],
                notes=(
                    *results[0].notes,
                    f"Analyzer toolchain: {versions}",
                    *(
                        f"Java inputs for {i.service}: {i.resolution.state.value}; "
                        f"{len(i.dependencies)} dependency JAR(s); scope {i.resolution.scope}; "
                        f"profiles {', '.join(i.resolution.profiles) or 'none'}. "
                        f"Preparation provenance (caller supplied): {i.resolution.preparation}. "
                        "MAZE performed source parsing and static JAR inspection."
                        for i in prepared.model.java_inputs
                        if i.sources
                    ),
                    "Logical scope: microservice smells and contract compatibility"
                    + (" and supporting checks." if include_supporting_checks else "."),
                ),
            ),
            *results[1:],
        )
    if baseline_note:
        results = tuple(
            replace(result, skipped_reason=baseline_note)
            if result.check_id == LogicalCheckId.OPENAPI_DIFF
            else result
            for result in results
        )
    report = AnalysisReport(
        results,
        settings.scope,
    )
    status = (
        PillarStatus.INCOMPLETE
        if any(r.status is AnalysisStatus.INCOMPLETE for r in results)
        else PillarStatus.FAILED
        if report.exit_code
        else PillarStatus.PASSED
    )
    return replace(identity, status=status, analysis=report, analysis_settings=settings)


async def analyze(
    prepared: PreparedAnalysis,
    pillar: Pillar,
    chain_length: int = 4,
    hub_degree: int = 5,
    *,
    include_supporting_checks: bool = False,
) -> PillarReport:
    """Compatibility entry point for CLI and callers selecting a pillar by enum."""
    analyzer: Analyzer = (
        LogicalAnalyzer(chain_length, hub_degree, include_supporting_checks)
        if pillar is Pillar.LOGICAL
        else UnimplementedAnalyzer(pillar)
    )
    verify_timing_location(prepared.cache.target)
    if prepared.baseline is not None:
        verify_timing_location(prepared.baseline)
    with timed(f"pillar.{pillar.value}"):
        return await analyzer.analyze(prepared)
