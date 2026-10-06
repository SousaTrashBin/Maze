"""Independent analyzers consume one preparation; cross-service context stays intact."""

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from orchestrator.core.base_validator import ValidationScope
from orchestrator.core.cache import extraction_scope
from orchestrator.core.models import AnalysisReport, AnalysisStatus, ValidationResult
from orchestrator.core.runner import run_validators
from orchestrator.core.services import owner
from orchestrator.core.toolchain import tool_versions
from orchestrator.logical_analysis.registry import build_validators
from orchestrator.pipeline.models import Pillar, PillarReport, PillarStatus
from orchestrator.pipeline.preparation import PreparedAnalysis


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

    async def analyze(self, prepared: PreparedAnalysis) -> PillarReport:
        prepared.verify()
        return await _analyze_logical(prepared, self.chain_length, self.hub_degree)


async def _analyze_logical(
    prepared: PreparedAnalysis, chain_length: int, hub_degree: int
) -> PillarReport:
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
        baseline=baseline, chain_length=chain_length, hub_degree=hub_degree
    )
    # Legacy validators still read source through invocation-scoped adapters.
    # This bridge is confined to logical analysis; future pillars receive the model
    # explicitly and must not depend on the scanner cache or context variables.
    with extraction_scope(prepared.validator_cache()):
        raw = await run_validators(validators, prepared.cache.target)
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
            replace(results[0], notes=(*results[0].notes, f"Analyzer toolchain: {versions}")),
            *results[1:],
        )
    if baseline_note:
        results = (
            *results,
            ValidationResult(validator_name="Baseline coverage", skipped_reason=baseline_note),
        )
    report = AnalysisReport(results)
    status = (
        PillarStatus.INCOMPLETE
        if any(r.status is AnalysisStatus.INCOMPLETE for r in results)
        else PillarStatus.FAILED
        if report.exit_code
        else PillarStatus.PASSED
    )
    return replace(identity, status=status, analysis=report)


async def analyze(
    prepared: PreparedAnalysis, pillar: Pillar, chain_length: int = 4, hub_degree: int = 5
) -> PillarReport:
    """Compatibility entry point for CLI and callers selecting a pillar by enum."""
    analyzer: Analyzer = (
        LogicalAnalyzer(chain_length, hub_degree)
        if pillar is Pillar.LOGICAL
        else UnimplementedAnalyzer(pillar)
    )
    return await analyzer.analyze(prepared)
