"""A bounded ablation pilot: shared labels, isolated inputs and retained preparations."""

import hashlib
import json
import shutil
import tempfile
from dataclasses import asdict, replace
from enum import StrEnum
from pathlib import Path
from time import perf_counter
from typing import Any

from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.analysis.runner import run_validators
from orchestrator.core.contracts.generation import (
    ContractSource,
    GenerationEngine,
    generation_requests,
)
from orchestrator.core.discovery.services import discover_services
from orchestrator.core.results import ValidationResult
from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.toolchain import tool_versions
from orchestrator.evaluation.static.engine import detector_fingerprint, detector_for
from orchestrator.evaluation.static.manifest import Detector, load_manifest
from orchestrator.evaluation.static.results import CaseResult, Counts, count_case, relative_location
from orchestrator.evaluation.static.topology import (
    RecoveryCounts,
    TopologyEvaluation,
    changes_from_native,
    evaluate_topology,
)
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.identity import fingerprint


class Variant(StrEnum):
    NATIVE = "native"
    CODE2DFD = "code2dfd"
    AUTOOAS = "autooas"
    COMBINED = "combined"


async def compare(
    manifest: Path, output: Path, selected_variants: tuple[Variant, ...] = tuple(Variant)
) -> dict[str, Any]:
    if (
        not selected_variants
        or len(set(selected_variants)) != len(selected_variants)
        or any(not isinstance(v, Variant) for v in selected_variants)
    ):
        raise ValueError("Select unique supported comparison variants")
    dataset = load_manifest(manifest)
    if any(case.detector is Detector.MICROFRESHENER_WOBBLY for case in dataset.cases):
        raise ValueError(
            "Wobbly has no native comparator; use labeled evaluation without integration ablation"
        )
    needs_generation = any(v in {Variant.AUTOOAS, Variant.COMBINED} for v in selected_variants)
    if needs_generation:
        if any(case.generation_manifest is None for case in dataset.cases):
            raise ValueError("Generation variants require a generation_manifest for every case")
        for case in dataset.cases:
            assert case.generation_manifest is not None
            _, requests = generation_requests(
                case.target, discover_services(case.target), case.target / case.generation_manifest
            )
            if any(r.engine is not GenerationEngine.AUTOOAS for r in requests):
                raise ValueError("This comparison requires AutoOAS generation inputs")
    if output.resolve().is_relative_to(manifest.parent.resolve()):
        raise ValueError("Comparison output must be outside the dataset")
    artifacts = output.parent / (output.stem + "-artifacts")
    if artifacts.exists() or output.exists():
        raise ValueError("Comparison artifacts already exist; select a new output path")
    identity = detector_fingerprint()
    sources = {case.id: fingerprint(case.target) for case in dataset.cases}
    variants = []
    topology: dict[tuple[Variant, str], TopologyEvaluation] = {}
    for variant in selected_variants:
        recovery = RecoveryCounts()
        totals = Counts()
        rows = []
        for case in dataset.cases:
            source = sources[case.id]
            with tempfile.TemporaryDirectory(prefix="maze-comparison-") as directory:
                target = Path(directory).resolve() / "source"
                shutil.copytree(case.target, target, symlinks=True)
                if fingerprint(target) != source:
                    raise ValueError("Comparison source changed during copying")
                isolated = replace(case, target=target)
                generated = variant in {Variant.AUTOOAS, Variant.COMBINED}
                started = perf_counter()
                try:
                    prepared = await prepare(
                        target,
                        generate_providers=generated,
                        extraction_mode=ExtractionMode.NATIVE
                        if variant is Variant.NATIVE
                        else ExtractionMode.RESEARCH,
                        use_code2dfd=variant in {Variant.CODE2DFD, Variant.COMBINED},
                        generation_manifest=target / case.generation_manifest
                        if generated and case.generation_manifest
                        else None,
                        contract_source=ContractSource.GENERATED
                        if generated
                        else ContractSource.DECLARED,
                        deployment_manifest=target / case.deployment_context
                        if case.deployment_context
                        else None,
                    )
                except (OSError, ScanError, TimeoutError) as exc:
                    seconds = perf_counter() - started
                    result = ValidationResult(
                        validator_name=detector_for(isolated).name,
                        failure_reason=f"Preparation failed ({type(exc).__name__}): {exc}",
                    )
                    counts = count_case(isolated, result)
                    totals += counts
                    recovery += RecoveryCounts(incomplete_cases=1)
                    row = CaseResult(isolated, result, source, seconds, counts).to_dict()
                    destination = (
                        artifacts / variant.value / hashlib.sha256(case.id.encode()).hexdigest()
                    )
                    destination.mkdir(parents=True)
                    row.update(
                        preparation_seconds=seconds,
                        analysis_seconds=None,
                        artifact=destination.relative_to(output.parent).as_posix(),
                        preparation_fingerprint=None,
                        preparation_coverage=None,
                        topology=None,
                        changes_from_native=None,
                    )
                    (destination / "result.json").write_text(json.dumps(row, indent=2) + "\n")
                    if fingerprint(target) != source or fingerprint(case.target) != source:
                        raise ValueError(
                            "Comparison source changed during failed preparation"
                        ) from exc
                    rows.append(row)
                    continue
                preparation_seconds = perf_counter() - started
                if any(c.engine.value != "autooas" for c in prepared.model.generated_contracts):
                    raise ValueError("This comparison requires AutoOAS generation inputs")
                started = perf_counter()
                report = await run_validators(
                    (detector_for(isolated),), target, context=prepared.analysis_context()
                )
                analysis_seconds = perf_counter() - started
                result = report.results[0]
                observed = evaluate_topology(prepared, isolated, result)
                topology[variant, case.id] = observed
                recovery += observed.counts
                counts = count_case(isolated, result)
                totals += counts
                destination = (
                    artifacts / variant.value / hashlib.sha256(case.id.encode()).hexdigest()
                )
                prepared.save(destination / "prepared")
                row = CaseResult(
                    isolated, result, source, preparation_seconds + analysis_seconds, counts
                ).to_dict()
                row.update(
                    topology=observed.to_dict(),
                    preparation_seconds=preparation_seconds,
                    analysis_seconds=analysis_seconds,
                    artifact=destination.relative_to(output.parent).as_posix(),
                    preparation_fingerprint=prepared.preparation_fingerprint,
                    deployment_context_fingerprint=prepared.cache.deployment_context.fingerprint
                    if prepared.cache.deployment_context
                    else None,
                    service_count=len(prepared.services),
                    resolved_client_bindings=sum(
                        b.destination is not None for b in prepared.model.rest.clients
                    ),
                    external_client_bindings=sum(
                        b.destination_kind.value == "external" for b in prepared.model.rest.clients
                    ),
                    unknown_client_bindings=sum(
                        b.destination_kind.value == "unknown" for b in prepared.model.rest.clients
                    ),
                    coverage_count=len(result.coverage),
                    preparation_coverage=[
                        c.to_dict() | {"file": relative_location(c.file, target)}
                        for c in prepared.model.coverage
                    ],
                    generated_contracts=[
                        {"service": c.service, "engine": c.engine.value, "generator": c.generator}
                        for c in prepared.model.generated_contracts
                    ],
                    code2dfd_revision=prepared.model.architecture.revision
                    if prepared.model.architecture
                    else None,
                )
                (destination / "result.json").write_text(json.dumps(row, indent=2) + "\n")
                if fingerprint(target) != source or fingerprint(case.target) != source:
                    raise ValueError("Comparison source changed during analysis")
                rows.append(row)
        fully_evaluated = not (
            totals.unevaluated_cases or totals.missing_coverage or totals.unexpected_coverage
        )
        tp, fp, fn = totals.true_positive, totals.false_positive, totals.false_negative
        variants.append(
            {
                "name": variant.value,
                "recovery_counts": asdict(recovery),
                "counts": totals.to_dict(),
                "precision": tp / (tp + fp) if fully_evaluated and tp + fp else None,
                "recall": tp / (tp + fn) if fully_evaluated and tp + fn else None,
                "preparation_seconds": sum(r["preparation_seconds"] for r in rows),
                "analysis_seconds": sum(
                    r["analysis_seconds"] for r in rows if r["analysis_seconds"] is not None
                )
                if any(r["analysis_seconds"] is not None for r in rows)
                else None,
                "cases": rows,
            }
        )
    for variant_report in variants:
        for row in variant_report["cases"]:
            current_topology = topology.get((Variant(variant_report["name"]), row["id"]))
            row["changes_from_native"] = (
                changes_from_native(current_topology, topology.get((Variant.NATIVE, row["id"])))
                if current_topology
                else None
            )
            (output.parent / row["artifact"] / "result.json").write_text(
                json.dumps(row, indent=2) + "\n"
            )
    if hashlib.sha256(manifest.read_bytes()).hexdigest() != dataset.manifest_fingerprint:
        raise ValueError("Comparison labels changed during analysis")
    if any(fingerprint(case.target) != sources[case.id] for case in dataset.cases):
        raise ValueError("Comparison source changed between variants")
    if detector_fingerprint() != identity:
        raise ValueError("Comparison analyzer changed during analysis")
    return {
        "schema_version": 4,
        "selected_variants": [v.value for v in selected_variants],
        "manifest_fingerprint": dataset.manifest_fingerprint,
        "detector_fingerprint": identity,
        "toolchain": dict(tool_versions()),
        "label_provenance": dataset.provenance,
        "variants": variants,
        "scope": "Hand-authored static source-declaration pilot, not runtime ground truth or representative accuracy. Full shared preparation is timed; only each case's labeled detector is evaluated. Sequential single runs include installed-tool cache effects, exclude setup and artifact writing; selected variant order is recorded. Coverage remains partial; metrics abstain where comparisons are unevaluated.",
    }
