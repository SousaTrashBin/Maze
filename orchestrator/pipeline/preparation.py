"""Portable extraction artifacts bound to source, baseline, and rule fingerprints."""

import asyncio
from dataclasses import replace
from pathlib import Path

import networkx as nx

from orchestrator.core.buf_contracts import extract_buf
from orchestrator.core.cache import ExtractionCache, extraction_scope
from orchestrator.core.config import read_config
from orchestrator.core.contracts import OpenApiSpecRepository
from orchestrator.core.coverage import CoverageReason
from orchestrator.core.deployment import context_coverage, load_context
from orchestrator.core.java_facts import extract_java
from orchestrator.core.maven import projects
from orchestrator.core.openapi_generation import (
    ContractSource,
    generate_contracts,
    generation_coverage,
    generation_requests,
)
from orchestrator.core.protobuf import extract_protobuf
from orchestrator.core.resilience import extract_resilience
from orchestrator.core.rest import extract_rest, with_java_facts
from orchestrator.core.scanner import run_semgrep
from orchestrator.core.services import discover_services, owner
from orchestrator.core.source import rule_path
from orchestrator.core.topology import (
    extract_topology,
)
from orchestrator.pipeline.identity import RULES as RULES
from orchestrator.pipeline.identity import contained as contained
from orchestrator.pipeline.identity import fingerprint as fingerprint
from orchestrator.pipeline.identity import rules_fingerprint as rules_fingerprint
from orchestrator.pipeline.java_dependencies import select_java_inputs
from orchestrator.pipeline.prepared import PreparedAnalysis as PreparedAnalysis
from orchestrator.pipeline.prepared import application_model as application_model


async def prepare(
    target: Path,
    baseline: Path | None = None,
    changes: tuple[str, ...] | None = None,
    *,
    generation_manifest: Path | None = None,
    contract_source: ContractSource = ContractSource.DECLARED,
    java_dependency_manifest: Path | None = None,
    use_code2dfd: bool = False,
    deployment_manifest: Path | None = None,
) -> PreparedAnalysis:
    target = target.resolve()
    contract_source = ContractSource(contract_source)
    if contract_source is ContractSource.GENERATED and generation_manifest is None:
        raise ValueError("Generated contract selection requires --generate-openapi")
    if not target.is_dir():
        raise ValueError("Source directory does not exist")
    baseline = baseline.resolve() if baseline is not None else None
    if baseline is not None and not baseline.is_dir():
        raise ValueError("Baseline directory does not exist")
    before = fingerprint(target)
    baseline_hash = fingerprint(baseline) if baseline else None
    cache = ExtractionCache(target)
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
            if generation_manifest:
                _, requests = generation_requests(target, services, generation_manifest)
                roots = {s.name: target / s.root for s in services}
                for request in requests:
                    selection = selected.service_for(roots[request.service])
                    if selection is None or (request.profile, request.framework) != (
                        selection.profile,
                        selection.framework,
                    ):
                        raise ValueError(
                            "Generated provider and deployment profile selections disagree"
                        )
                    config = read_config(roots[request.service], cache=cache)
                    prefix = config.get(
                        "quarkus.http.root-path"
                        if selection.framework == "quarkus"
                        else "server.servlet.context-path",
                        "/",
                    )
                    if prefix.rstrip("/") != request.context_path.rstrip("/"):
                        raise ValueError(
                            "Generated provider and selected HTTP context paths disagree"
                        )
        await asyncio.gather(*(run_semgrep(target, rule_path(rule), cache=cache) for rule in RULES))
        cache.java_inputs = select_java_inputs(target, services, java_dependency_manifest)
        generated = (
            await generate_contracts(target, services, generation_manifest)
            if generation_manifest
            else ()
        )
        java = await extract_java(target, services, cache=cache)
        rest = extract_rest(target, services, java, cache=cache)
        cache.rest = with_java_facts(rest, java)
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
        cache.spec_coverage[target] = (
            *cache.spec_coverage.get(target, ()),
            *(generation_coverage(c) for c in generated),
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
        replace(application_model(cache, services, baseline), generated_contracts=generated),
        tuple(sorted(affected)),
        changes,
        before,
        baseline_hash,
        rules_fingerprint(),
        baseline,
        contract_source=contract_source,
    )
    prepared.verify()
    return prepared
