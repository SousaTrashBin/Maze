"""Opt-in research reports reuse a verified preparation without changing CI gates."""

import json
from dataclasses import asdict
from io import StringIO
from pathlib import Path
from time import perf_counter

from orchestrator.cli.groups import ReportView
from orchestrator.cli.markdown import MarkdownReporter, code, prose
from orchestrator.cli.reporting import TextReporter
from orchestrator.core.cache import extraction_scope
from orchestrator.core.databases import DatabaseExtraction, extract_databases
from orchestrator.core.microfreshener import CHECK_ID, SKIPPED_DETECTORS, analyze_microfreshener
from orchestrator.core.models import AnalysisReport, ValidationResult
from orchestrator.core.scanner import ScanError
from orchestrator.core.toolchain import tool_versions
from orchestrator.logical_analysis.infra_analysis.shared_persistency import (
    SharedPersistencyValidator,
)
from orchestrator.pipeline.preparation import PreparedAnalysis


async def run_pilot(
    prepared: PreparedAnalysis,
    output: Path,
    detectors: tuple[str, ...] = ("shared-persistency", "wobbly"),
) -> int:
    if (
        not detectors
        or len(set(detectors)) != len(detectors)
        or any(d not in {"shared-persistency", "wobbly"} for d in detectors)
    ):
        raise ValueError("Select supported research detectors explicitly")
    prepared.verify()
    output = output.resolve()
    if output.is_relative_to(prepared.cache.target) or (
        prepared.baseline is not None and output.is_relative_to(prepared.baseline)
    ):
        raise ValueError("Pilot output must be outside candidate and baseline source trees")
    if output.exists():
        raise ValueError("Pilot output already exists; select a new directory")
    started = perf_counter()
    engine = None
    native = None
    try:
        with extraction_scope(prepared.validator_cache()):
            databases = (
                await extract_databases(prepared.cache.target, prepared.services)
                if "shared-persistency" in detectors
                else DatabaseExtraction((), ())
            )
            if "shared-persistency" in detectors:
                native = SharedPersistencyValidator().validate_facts(databases)
            engine = await analyze_microfreshener(
                databases,
                prepared.services,
                prepared.model.calls,
                prepared.preparation_fingerprint,
                prepared.model.resilience,
                detectors,
            )
        selected = engine.results
    except (OSError, ScanError, TimeoutError) as exc:
        selected = tuple(
            ValidationResult(
                validator_name="microFreshener: " + detector,
                check_id=CHECK_ID
                if detector == "shared-persistency"
                else "research.microfreshener.wobbly",
                failure_reason=f"Research pilot incomplete ({type(exc).__name__}): {exc}",
            )
            for detector in detectors
        )
    seconds = perf_counter() - started
    prepared.verify()
    results = (
        *selected,
        *(
            ValidationResult(
                validator_name="microFreshener: " + name,
                check_id="research.microfreshener." + name,
                skipped_reason=reason,
            )
            for name, reason in (
                *SKIPPED_DETECTORS,
                *(
                    (name, "Detector not selected for this research run.")
                    for name in ("shared_persistency", "wobbly")
                    if name.replace("_", "-") not in detectors
                ),
            )
        ),
    )
    report = AnalysisReport(results)
    native_keys = (
        {v.presentation.identity for v in native.violations if v.presentation} if native else set()
    )
    engine_keys = {
        v.presentation.identity
        for r in selected
        if r.check_id == CHECK_ID
        for v in r.violations
        if v.presentation
    }
    comparison = (
        {
            "matched": len(native_keys & engine_keys),
            "native_only": len(native_keys - engine_keys),
            "microfreshener_only": len(engine_keys - native_keys),
        }
        if engine is not None and native is not None
        else None
    )
    context = prepared.cache.deployment_context
    revision = engine.engine_revision if engine else dict(tool_versions())["microfreshener"]
    data = {
        "schema_version": 2,
        "kind": "microfreshener_research_pilot",
        "sample": prepared.sample,
        "source_revision": prepared.source_revision,
        "source_fingerprint": prepared.source_fingerprint,
        "baseline_fingerprint": prepared.baseline_fingerprint,
        "rule_fingerprint": prepared.rule_fingerprint,
        "preparation_fingerprint": prepared.preparation_fingerprint,
        "deployment_context": context.metadata() if context else None,
        "deployment_context_name": context.name if context else None,
        "deployment_context_fingerprint": context.fingerprint if context else None,
        "engine_revision": revision,
        "engine_installation_fingerprint": engine.installation_fingerprint if engine else None,
        "evidence_fingerprint": engine.evidence_fingerprint if engine else None,
        "selected_detectors": list(detectors),
        "operation_evidence": [
            dict(evidence_id=f.evidence_id, **asdict(f)) for f in prepared.model.resilience
        ],
        "comparisons": {"shared-persistency": comparison, "wobbly": None},
        "results": [r.to_dict() for r in results],
        "native": native.to_dict() if native else None,
        "comparison": comparison,
        "comparison_scope": "Same extracted inputs; agreement is not independent accuracy evidence.",
        "refactoring_suggestions": [s.to_dict() for s in engine.suggestions] if engine else [],
        "elapsed_seconds": seconds,
        "preparation_seconds": None,
        "preparation_scope": "Existing verified preparation reused; analyzer and cached database-fact adaptation are timed, artifact writing is excluded.",
        "coverage_complete": False,
        "scope": "Bounded source-declaration research pilot, excluded from required logical check inventory and CI gate evidence. Refactoring suggestions are not applied. Runtime calls, full call-path protection, effective database profiles, ingress, teams and co-hosting are not established. Resilience evidence is bounded to versioned direct clients. Security/energy remain unimplemented.",
    }
    summary = "# MAZE microFreshener research pilot\n\nCoverage: **partial**. This report is excluded from CI gate evidence.\n\n"
    summary += f"Sample: {prose(prepared.sample)}; engine revision: {code(revision)}.\n\n"
    summary += f"Elapsed analysis: {seconds:.3f}s. Existing preparation reused; preparation cost was not measured.\n\n"
    summary += MarkdownReporter(prepared.cache.target).render(
        report, ReportView.DEBUG, include_outcome=False
    )
    summary += "\n## Native comparison\n\n" + (
        f"Matched: {comparison['matched']}; native only: {comparison['native_only']}; microFreshener only: {comparison['microfreshener_only']}. Agreement uses shared facts and does not establish accuracy.\n\n"
        if comparison
        else "Shared-persistence comparison unavailable or not selected. Wobbly has no native comparator.\n\n"
    )
    if engine and engine.suggestions:
        summary += "## Upstream refactoring suggestions\n\nThese are design options, not verified fixes; none are applied.\n\n"
        for suggestion in engine.suggestions:
            summary += f"- {code(suggestion.subject)}: {prose(suggestion.name)} — {prose(suggestion.description)}\n"
    summary += "\nFull evidence: [microfreshener.json](microfreshener.json).\n"
    text = StringIO()
    TextReporter(
        source_root=prepared.cache.target,
        view=ReportView.DEBUG,
        heading="MAZE microFreshener research pilot",
        outcome="Coverage: partial; excluded from CI gate evidence.",
    ).render(report, stream=text)
    output.mkdir(parents=True)
    (output / "microfreshener.json").write_text(json.dumps(data, indent=2) + "\n")
    (output / "summary.md").write_text(summary)
    (output / "report.txt").write_text(text.getvalue())
    return int(
        bool(
            report.exit_code
            or (
                comparison is not None
                and (comparison["native_only"] or comparison["microfreshener_only"])
            )
        )
    )
