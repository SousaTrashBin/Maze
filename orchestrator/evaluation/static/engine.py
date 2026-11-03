"""Evaluate the fixed source-analysis stack against independently recorded labels."""

import hashlib
from collections.abc import Callable
from dataclasses import asdict, replace
from pathlib import Path
from time import perf_counter
from typing import Any

from orchestrator.core.analysis.base_validator import BaseValidator
from orchestrator.core.analysis.runner import run_validators
from orchestrator.core.results import ValidationResult
from orchestrator.core.tooling.java_helpers import JAVA_HELPERS
from orchestrator.core.tooling.toolchain import ROOT, tool_versions
from orchestrator.evaluation.static.manifest import Detector, LabeledCase, load_manifest
from orchestrator.evaluation.static.results import CaseResult, Counts, count_case
from orchestrator.evaluation.static.topology import RecoveryCounts, evaluate_topology
from orchestrator.logical_analysis.contracts.buf_compatibility import BufCompatibilityValidator
from orchestrator.logical_analysis.contracts.provider_spec_drift import ProviderSpecDriftValidator
from orchestrator.logical_analysis.contracts.rest_compatibility import RestCompatibilityValidator
from orchestrator.logical_analysis.graph.cyclic_dependency import CyclicDependencyValidator
from orchestrator.logical_analysis.infrastructure.hardcoded_endpoints import (
    HardcodedEndpointsValidator,
)
from orchestrator.logical_analysis.infrastructure.shared_persistency import (
    SharedPersistencyValidator,
)
from orchestrator.pipeline.ingestion import build_application_model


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
    detector_identity = detector_fingerprint()
    rows = []
    totals = Counts()
    recovery_totals = RecoveryCounts()
    for case in dataset.cases:
        detector = detector_for(case)
        started = perf_counter()
        model = None
        source_identity = ""
        try:
            model = await build_application_model(
                case.target,
                deployment_context=case.target / case.deployment_context
                if case.deployment_context
                else None,
            )
            source_identity = model.source_fingerprint
            report = await run_validators((detector,), model)
            result = report.results[0]
            if model.ingestion_failures:
                failures = list(model.ingestion_failures)
                if result.failure_reason and result.failure_reason not in failures:
                    failures.append(result.failure_reason)
                result = replace(result, skipped_reason=None, failure_reason="; ".join(failures))
        except Exception as exc:
            result = ValidationResult(
                validator_name=detector.name,
                check_id=detector.check_id,
                failure_reason=f"Source evaluation incomplete ({type(exc).__name__}: {exc})",
            )
        seconds = perf_counter() - started
        counts = count_case(case, result)
        totals += counts
        row = CaseResult(case, result, source_identity, seconds, counts).to_dict()
        if case.dependencies is not None:
            if model is not None:
                topology = evaluate_topology(model, case, result)
                row["topology"] = topology.to_dict()
                recovery_totals += topology.counts
            else:
                recovery_totals += RecoveryCounts(incomplete_cases=1)
                row["topology"] = None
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
        "schema_version": 3,
        "toolchain": dict(tool_versions()),
        "manifest_fingerprint": dataset.manifest_fingerprint,
        "detector_fingerprint": detector_identity,
        "label_provenance": dataset.provenance,
        "counts": totals.to_dict(),
        "recovery_counts": asdict(recovery_totals),
        "precision": tp / (tp + fp) if fully_evaluated and tp + fp else None,
        "recall": tp / (tp + fn) if fully_evaluated and tp + fn else None,
        "cases": rows,
        "scope": "Hand-authored static regression cases; framework source fragments, not dynamic ground truth or general accuracy evidence.",
    }
