"""Run hand-labeled cases without compiling or executing sample applications."""

import argparse
import asyncio
import hashlib
import json
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import asdict, replace
from pathlib import Path
from time import perf_counter
from typing import Any

from orchestrator.core.base_validator import BaseValidator
from orchestrator.core.cache import ExtractionCache, extraction_scope
from orchestrator.core.databases import DatabaseExtraction
from orchestrator.core.java_tools import JAVA_HELPERS
from orchestrator.core.microfreshener import analyze_microfreshener
from orchestrator.core.models import ValidationResult
from orchestrator.core.runner import run_validators
from orchestrator.core.scanner import ScanError
from orchestrator.core.toolchain import ROOT, tool_versions
from orchestrator.evaluation.manifest import Detector, LabeledCase, load_manifest
from orchestrator.evaluation.results import CaseResult, Counts, count_case
from orchestrator.logical_analysis.contract_analysis.grpc_compatibility import (
    GrpcCompatibilityValidator,
)
from orchestrator.logical_analysis.contract_analysis.provider_spec_drift import (
    ProviderSpecDriftValidator,
)
from orchestrator.logical_analysis.contract_analysis.rest_compatibility import (
    RestCompatibilityValidator,
)
from orchestrator.logical_analysis.graph_analysis.cyclic_dependency import CyclicDependencyValidator
from orchestrator.logical_analysis.infra_analysis.shared_persistency import (
    SharedPersistencyValidator,
)
from orchestrator.pipeline.preparation import fingerprint, prepare


def detector_for(case: LabeledCase) -> BaseValidator:
    factories: dict[Detector, Callable[[], BaseValidator]] = {
        Detector.REST: RestCompatibilityValidator,
        Detector.PROVIDER_DRIFT: ProviderSpecDriftValidator,
        Detector.LEGACY_GRPC: GrpcCompatibilityValidator,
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
                        generation_manifest=target / case.generation_manifest
                        if case.generation_manifest
                        else None,
                        deployment_manifest=target / case.deployment_context
                        if case.deployment_context
                        else None,
                    )
                    preparation_seconds = perf_counter() - started
                    started = perf_counter()
                    with extraction_scope(prepared.validator_cache()):
                        report = await run_validators((detector_for(isolated),), target)
                    prepared.verify()
                    result = report.results[0]
                except (OSError, ScanError, TimeoutError) as exc:
                    result = ValidationResult(
                        validator_name="Provider specification drift",
                        failure_reason=f"Preparation incomplete: {exc}",
                    )
            else:
                with extraction_scope(ExtractionCache(target)):
                    report = await run_validators((detector_for(isolated),), target)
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument(
        "--compare-integrations",
        action="store_true",
        help="Compare native, Code2DFD, AutoOAS and combined preparation; preserve bundles beside the output",
    )
    parser.add_argument(
        "--variant",
        action="append",
        choices=("native", "code2dfd", "autooas", "combined"),
        help="Repeat to select integration comparison variants; defaults to all four",
    )
    args = parser.parse_args()
    if args.variant and not args.compare_integrations:
        parser.error("--variant requires --compare-integrations")
    if args.variant and len(set(args.variant)) != len(args.variant):
        parser.error("--variant must not contain duplicates")
    if args.output.resolve().is_relative_to(args.manifest.parent.resolve()):
        parser.error("Evaluation output must be outside the dataset")
    if args.compare_integrations:
        from orchestrator.evaluation.comparison import Variant, compare

        result = asyncio.run(
            compare(
                args.manifest,
                args.output,
                tuple(Variant(v) for v in args.variant) if args.variant else tuple(Variant),
            )
        )
    else:
        result = asyncio.run(evaluate(args.manifest))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    if args.compare_integrations:
        return int(
            any(
                v["counts"]["false_positive"]
                or v["counts"]["false_negative"]
                or v["counts"]["incomplete_cases"]
                or v["recovery_counts"]["extra_edges"]
                or v["recovery_counts"]["missed_edges"]
                or v["recovery_counts"]["extra_unresolved"]
                or v["recovery_counts"]["missed_unresolved"]
                or v["recovery_counts"]["incomplete_cases"]
                for v in result["variants"]
            )
        )
    return int(
        result["counts"]["false_positive"] > 0
        or result["counts"]["false_negative"] > 0
        or result["counts"]["unevaluated_cases"] > 0
        or result["counts"]["missing_coverage"] > 0
        or result["counts"]["unexpected_coverage"] > 0
    )


if __name__ == "__main__":
    raise SystemExit(main())
