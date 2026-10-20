"""Run hand-labeled cases without compiling or executing sample applications."""

import hashlib
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import asdict, replace
from pathlib import Path
from time import perf_counter
from typing import Any

from orchestrator.core.analysis.base_validator import BaseValidator
from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.analysis.runner import run_validators
from orchestrator.core.integrations.microfreshener.adapter import analyze_microfreshener
from orchestrator.core.persistence.databases import DatabaseExtraction
from orchestrator.core.results import ValidationResult
from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.java_helpers import JAVA_HELPERS
from orchestrator.core.tooling.toolchain import ROOT, tool_versions
from orchestrator.evaluation.static.manifest import Detector, LabeledCase, load_manifest
from orchestrator.evaluation.static.results import CaseResult, Counts, count_case
from orchestrator.logical_analysis.contracts.buf_compatibility import (
    BufCompatibilityValidator,
)
from orchestrator.logical_analysis.contracts.provider_spec_drift import (
    ProviderSpecDriftValidator,
)
from orchestrator.logical_analysis.contracts.rest_compatibility import (
    RestCompatibilityValidator,
)
from orchestrator.logical_analysis.graph.cyclic_dependency import CyclicDependencyValidator
from orchestrator.logical_analysis.infrastructure.hardcoded_endpoints import (
    HardcodedEndpointsValidator,
)
from orchestrator.logical_analysis.infrastructure.shared_persistency import (
    SharedPersistencyValidator,
)
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.identity import fingerprint


def detector_for(case: LabeledCase) -> BaseValidator:
    factories: dict[Detector, Callable[[], BaseValidator]] = {
        Detector.HARDCODED_ENDPOINTS: HardcodedEndpointsValidator,
        Detector.REST: RestCompatibilityValidator,
        Detector.PROVIDER_DRIFT: ProviderSpecDriftValidator,
        Detector.GRPC: BufCompatibilityValidator,
        Detector.CYCLE: CyclicDependencyValidator,
        Detector.SHARED_DATABASE: SharedPersistencyValidator,
    }
    return factories[case.detector]()


def detector_fingerprint() -> str:
    digest = hashlib.sha256()
    inputs = (
        *sorted((ROOT / "orchestrator").rglob("*.py")),
        *sorted((ROOT / "orchestrator/rules").glob("*.yml")),
        ROOT / "toolchain.lock.json",
        ROOT / "uv.lock",
        *(path for helper in JAVA_HELPERS for path in helper.sources(ROOT)),
    )
    for path in inputs:
        digest.update(path.relative_to(ROOT).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


async def evaluate(manifest: Path) -> dict[str, Any]:
    dataset = load_manifest(manifest)
    if any(c.dependencies is not None for c in dataset.cases):
        raise ValueError(
            "Topology labels require --compare-integrations; use --variant native for a native-only evaluation"
        )
    detector_identity = detector_fingerprint()
    rows = []
    totals = Counts()
    for case in dataset.cases:
        source_identity = fingerprint(case.target)
        with tempfile.TemporaryDirectory(prefix="maze-evaluation-") as directory:
            target = Path(directory).resolve() / "source"
            shutil.copytree(case.target, target, symlinks=True)
            isolated = replace(case, target=target)
            if fingerprint(target) != source_identity:
                raise ValueError(f"Evaluation source changed during copying: {case.id}")
            started = perf_counter()
            preparation_seconds = None
            operation_evidence = None
            if case.detector is Detector.MICROFRESHENER_WOBBLY:
                try:
                    prepared = await prepare(
                        target,
                        extraction_mode=ExtractionMode.NATIVE,
                        deployment_manifest=target / case.deployment_context
                        if case.deployment_context
                        else None,
                    )
                    preparation_seconds = perf_counter() - started
                    started = perf_counter()
                    prepared.verify()
                    engine = await analyze_microfreshener(
                        DatabaseExtraction((), ()),
                        prepared.services,
                        prepared.model.calls,
                        prepared.preparation_fingerprint,
                        prepared.model.resilience,
                        ("wobbly",),
                    )
                    prepared.verify()
                    result = engine.result
                    operation_evidence = [
                        dict(evidence_id=f.evidence_id, **asdict(f))
                        for f in prepared.model.resilience
                    ]
                except (OSError, ScanError, TimeoutError) as exc:
                    result = ValidationResult(
                        validator_name="microFreshener: Wobbly interactions",
                        check_id="research.microfreshener.wobbly",
                        failure_reason=f"Research evaluation incomplete ({type(exc).__name__}): {exc}",
                    )
            elif case.detector is Detector.PROVIDER_DRIFT:
                try:
                    prepared = await prepare(
                        target,
                        extraction_mode=ExtractionMode.NATIVE,
                        generation_manifest=target / case.generation_manifest
                        if case.generation_manifest
                        else None,
                        deployment_manifest=target / case.deployment_context
                        if case.deployment_context
                        else None,
                    )
                    preparation_seconds = perf_counter() - started
                    started = perf_counter()
                    report = await run_validators(
                        (detector_for(isolated),), target, context=prepared.analysis_context()
                    )
                    prepared.verify()
                    result = report.results[0]
                except (OSError, ScanError, TimeoutError) as exc:
                    result = ValidationResult(
                        validator_name="Provider specification drift",
                        failure_reason=f"Preparation incomplete: {exc}",
                    )
            else:
                report = await run_validators(
                    (detector_for(isolated),),
                    target,
                    context=AnalysisContext(
                        ExtractionCache(target, extraction_mode=ExtractionMode.NATIVE)
                    ),
                )
                result = report.results[0]
            seconds = perf_counter() - started
            if (
                fingerprint(target) != source_identity
                or fingerprint(case.target) != source_identity
            ):
                raise ValueError(f"Evaluation source changed during analysis: {case.id}")
            counts = count_case(isolated, result)
            totals += counts
            row = CaseResult(isolated, result, source_identity, seconds, counts).to_dict()
            if case.detector in {Detector.MICROFRESHENER_WOBBLY, Detector.PROVIDER_DRIFT}:
                row.update(
                    preparation_seconds=preparation_seconds,
                    operation_evidence=operation_evidence,
                    native_comparator=None,
                )
            rows.append(row)
    if hashlib.sha256(manifest.read_bytes()).hexdigest() != dataset.manifest_fingerprint:
        raise ValueError("Evaluation manifest changed during analysis")
    if detector_fingerprint() != detector_identity:
        raise ValueError("Evaluation detector changed during analysis")
    tp, fp, fn = totals.true_positive, totals.false_positive, totals.false_negative
    fully_evaluated = not (
        totals.unevaluated_cases or totals.missing_coverage or totals.unexpected_coverage
    )
    return {
        "schema_version": 2,
        "toolchain": dict(tool_versions()),
        "manifest_fingerprint": dataset.manifest_fingerprint,
        "detector_fingerprint": detector_identity,
        "label_provenance": dataset.provenance,
        "counts": totals.to_dict(),
        "precision": tp / (tp + fp) if fully_evaluated and tp + fp else None,
        "recall": tp / (tp + fn) if fully_evaluated and tp + fn else None,
        "cases": rows,
        "scope": "Hand-authored static regression cases; framework source fragments, not dynamic ground truth or general accuracy evidence.",
    }
