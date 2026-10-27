"""Portable extraction artifacts bound to source, baseline, and rule fingerprints."""

from dataclasses import replace
from pathlib import Path

import networkx as nx

from orchestrator.core.analysis.cache import ExtractionCache, extraction_scope
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.communication.http import extract_rest, with_java_facts
from orchestrator.core.communication.resilience import extract_resilience
from orchestrator.core.communication.topology import extract_topology
from orchestrator.core.contracts.buf import extract_buf
from orchestrator.core.contracts.generation import (
    ContractSource,
    GeneratedContract,
    generate_contracts,
    generation_requests,
    verify_generation_context,
)
from orchestrator.core.contracts.openapi_repository import OpenApiSpecRepository
from orchestrator.core.contracts.protobuf import extract_protobuf
from orchestrator.core.coverage import CoverageReason
from orchestrator.core.discovery.config import read_config
from orchestrator.core.discovery.deployment import context_coverage, load_context
from orchestrator.core.discovery.maven import projects
from orchestrator.core.discovery.services import discover_services, owner
from orchestrator.core.java.extraction import extract_java
from orchestrator.core.source import rule_path
from orchestrator.core.tooling.execution import timed, verify_timing_location
from orchestrator.core.tooling.semgrep import run_semgrep_many
from orchestrator.pipeline.preparation.identity import RULES, fingerprint, rules_fingerprint
from orchestrator.pipeline.preparation.java_dependencies import select_java_inputs
from orchestrator.pipeline.preparation.models import PreparedAnalysis, application_model


async def prepare(
    target: Path,
    baseline: Path | None = None,
    changes: tuple[str, ...] | None = None,
    *,
    generation_manifest: Path | None = None,
    baseline_generation_manifest: Path | None = None,
    contract_source: ContractSource = ContractSource.AUTO,
    java_dependency_manifest: Path | None = None,
    use_code2dfd: bool | None = None,
    extraction_mode: ExtractionMode = ExtractionMode.RESEARCH,
    generate_providers: bool | None = None,
    deployment_manifest: Path | None = None,
) -> PreparedAnalysis:
    target = target.resolve()
    contract_source = ContractSource(contract_source)
    extraction_mode = ExtractionMode(extraction_mode)
    if use_code2dfd and extraction_mode is ExtractionMode.NATIVE:
        raise ValueError("--code2dfd conflicts with --extraction-mode native")
    if (
        contract_source is ContractSource.GENERATED
        and generation_manifest is None
        and deployment_manifest is None
    ):
        raise ValueError(
            "Generated contract selection requires --generate-openapi or --deployment-context"
        )
    if not target.is_dir():
        raise ValueError("Source directory does not exist")
    baseline = baseline.resolve() if baseline is not None else None
    verify_timing_location(target)
    if baseline is not None:
        verify_timing_location(baseline)
    if baseline is not None and not baseline.is_dir():
        raise ValueError("Baseline directory does not exist")
    if baseline_generation_manifest is not None and baseline is None:
        raise ValueError("Baseline generation requires a baseline source directory")
    baseline_generated: tuple[GeneratedContract, ...] = ()
    before = fingerprint(target)
    baseline_hash = fingerprint(baseline) if baseline else None
    cache = ExtractionCache(target)
    cache.extraction_mode = extraction_mode
    cache.generation_manifest = generation_manifest
    cache.generate_providers = generate_providers
    cache.deployment_context = (
        load_context(target, deployment_manifest) if deployment_manifest else None
    )
    cache.use_code2dfd = use_code2dfd
    with extraction_scope(cache):
        tuple(projects(target, cache=cache))
        services = discover_services(target, cache=cache)
        cache.java_services = services
        if cache.deployment_context is not None:
            selected = cache.deployment_context
            if not {s.root for s in selected.services}.issubset(s.root for s in services):
                raise ValueError("Deployment selection names an undiscovered service root")
            for selected_service in selected.services:
                if any(
                    owner(p, services) != selected_service.root
                    for p in selected_service.config_files
                ):
                    raise ValueError("Selected configuration belongs to another service")
                read_config(target / selected_service.root, cache=cache)
        if generation_manifest is not None:
            _, requests = generation_requests(target, services, generation_manifest)
            verify_generation_context(target, services, requests, cache)
        await run_semgrep_many(target, tuple(rule_path(rule) for rule in RULES), cache=cache)
        cache.java_inputs = select_java_inputs(target, services, java_dependency_manifest)
        with timed("preparation.java"):
            java = await extract_java(target, services, cache=cache)
        rest = extract_rest(target, services, java, cache=cache)
        cache.rest = with_java_facts(rest, java)
        with timed("preparation.providers"):
            await AnalysisContext(cache, contract_source=contract_source).ensure_providers()
        generated = cache.generated_contracts
        cache.resilience = extract_resilience(target, services, java, cache.rest, cache=cache)
        cache.graph = await extract_topology(target, services, cache.rest, java, cache=cache)
        if cache.deployment_context is not None:
            cache.graph.graph["coverage"] = (
                *cache.graph.graph["coverage"],
                *context_coverage(cache.deployment_context),
            )
        cache.protobuf = extract_protobuf(target, services)
        cache.buf = await extract_buf(target, services)
        if baseline is not None:
            baseline_buf = await extract_buf(baseline)
            cache.buf = replace(
                cache.buf,
                baseline_images=baseline_buf.images,
                coverage=(*cache.buf.coverage, *baseline_buf.coverage),
            )
        repository = OpenApiSpecRepository(cache=cache)
        repository.load(target)
        if baseline is not None:
            repository.load(baseline)
            if baseline_generation_manifest is not None:
                baseline_generation_manifest = (baseline / baseline_generation_manifest).resolve()
                baseline_cache = ExtractionCache(
                    baseline, extraction_mode=ExtractionMode.NATIVE, execution=cache.execution
                )
                with extraction_scope(baseline_cache):
                    baseline_generated = await generate_contracts(
                        baseline,
                        discover_services(baseline, cache=baseline_cache),
                        baseline_generation_manifest,
                        cache=baseline_cache,
                    )
    affected = {s.name for s in services}
    if changes is not None:
        affected = set()
        for path in changes:
            # Unknown/root changes (including removed services) conservatively affect all.
            service = owner(path, services)
            if service is None:
                affected = {s.name for s in services}
                break
            affected.add(service)
        resolved_exchange_positions = {
            (binding.file, binding.line, binding.column, "exchange")
            for binding in cache.rest.clients
            if binding.check_id == "rest-exchange" and binding.destination is not None
        }
        if cache.graph.graph.get("unresolved_calls") or any(
            issue.reason is CoverageReason.UNSUPPORTED_SOURCE
            or issue.reason is CoverageReason.UNSUPPORTED
            and issue.call_name is not None
            and (issue.file, issue.line, issue.column, issue.call_name)
            not in resolved_exchange_positions
            for issue in cache.graph.graph.get("coverage", ())
        ):
            # Unknown source APIs or destinations may hide consumers of a changed service.
            affected = {s.name for s in services}
        for service in tuple(affected):
            affected.update(nx.ancestors(cache.graph, service))
    prepared = PreparedAnalysis(
        cache,
        replace(
            application_model(cache, services, baseline),
            generated_contracts=generated,
            baseline_generated_contracts=baseline_generated,
        ),
        tuple(sorted(affected)),
        changes,
        before,
        baseline_hash,
        rules_fingerprint(),
        baseline,
        contract_source=contract_source,
        baseline_generation_manifest=baseline_generation_manifest.relative_to(baseline).as_posix()
        if baseline_generation_manifest is not None and baseline is not None
        else None,
    )
    prepared.verify()
    return prepared
