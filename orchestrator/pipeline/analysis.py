"""Independent analyzers consume one preparation; cross-service context stays intact."""

from dataclasses import replace
from pathlib import Path

from orchestrator.cli.options import AnalysisGroup, AnalysisOptions
from orchestrator.cli.registry import build_validators
from orchestrator.core.base_validator import ValidationScope
from orchestrator.core.cache import extraction_scope
from orchestrator.core.models import AnalysisReport, AnalysisStatus, ValidationResult
from orchestrator.core.runner import run_validators
from orchestrator.core.services import owner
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
        service = owner(path.as_posix(), prepared.services)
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


async def analyze(
    prepared: PreparedAnalysis, pillar: Pillar, chain_length: int = 4, hub_degree: int = 5
) -> PillarReport:
    prepared.verify()
    common = dict(
        sample=prepared.sample,
        source_revision=prepared.source_revision,
        source_fingerprint=prepared.source_fingerprint,
        rule_fingerprint=prepared.rule_fingerprint,
        baseline_fingerprint=prepared.baseline_fingerprint,
        affected_services=prepared.affected,
    )
    if pillar is not Pillar.LOGICAL:
        return PillarReport(
            pillar,
            PillarStatus.NOT_IMPLEMENTED,
            **common,
            reason="No static analyzer/model implemented; no score or estimate produced.",
        )
    baseline = prepared.baseline
    baseline_note = None
    if baseline is not None and not prepared.cache.specs.get(baseline):
        baseline = None
        baseline_note = (
            "Baseline checkout has no existing OpenAPI specs; compatibility was not checked."
        )
    options = AnalysisOptions(
        target=prepared.cache.target,
        groups=frozenset(AnalysisGroup),
        baseline=baseline,
        chain_length=chain_length,
        hub_degree=hub_degree,
    )
    with extraction_scope(prepared.cache):
        validators = build_validators(options)
        raw = await run_validators(validators, prepared.cache.target)
    results = []
    for result, validator in zip(raw.results, validators, strict=True):
        scoped = scope_result(result, prepared, validator.scope)
        findings = []
        for finding in scoped.violations:
            path = Path(finding.file)
            if path.is_absolute() and path.is_relative_to(prepared.cache.target):
                finding = replace(finding, file=path.relative_to(prepared.cache.target).as_posix())
            findings.append(finding)
        results.append(replace(scoped, violations=tuple(findings)))
    results = tuple(results)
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
    return PillarReport(pillar, status, **common, analysis=report)
