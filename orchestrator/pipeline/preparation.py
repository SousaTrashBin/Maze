"""Portable extraction artifacts bound to source, baseline, and rule fingerprints."""

import asyncio
import hashlib
import json
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

import networkx as nx

from orchestrator.core.application import ApplicationModel, ContractDocument, MavenModule
from orchestrator.core.buf_contracts import BufFacts, extract_buf
from orchestrator.core.cache import ExtractionCache, extraction_scope
from orchestrator.core.code2dfd import (
    source_identity,
    verify_architecture,
    verify_binding_agreement,
)
from orchestrator.core.config import read_config
from orchestrator.core.contracts import OpenApiSpecRepository
from orchestrator.core.coverage import CoverageReason
from orchestrator.core.deployment import context_coverage, load_context
from orchestrator.core.java_facts import extract_java
from orchestrator.core.java_inputs import dependency_coverage
from orchestrator.core.java_tools import JAVA_HELPERS
from orchestrator.core.maven import MavenProject, projects
from orchestrator.core.openapi_generation import (
    ContractSource,
    generate_contracts,
    generation_coverage,
    generation_requests,
    verify_generated,
)
from orchestrator.core.protobuf import extract_protobuf
from orchestrator.core.resilience import extract_resilience, verify_resilience
from orchestrator.core.rest import extract_rest, with_java_facts
from orchestrator.core.scanner import run_semgrep
from orchestrator.core.services import Service, discover_services, owner
from orchestrator.core.source import rule_path, source_excerpt
from orchestrator.core.topology import (
    UnresolvedCall,
    architecture_call_coverage,
    architecture_calls,
    extract_topology,
)
from orchestrator.pipeline.java_dependencies import select_java_inputs, verify_java_inputs

FINGERPRINT_IGNORED = frozenset({".git", ".github", ".venv", "node_modules", "__pycache__"})
RULES = (
    "infra-rules.yml",
    "persistency-rules.yml",
    "contract-rules.yml",
    "json-schema-rules.yml",
    "crudy-service-rules.yml",
    "graph-rules.yml",
)


def fingerprint(directory: Path) -> str:
    return source_identity(directory)


def rules_fingerprint() -> str:
    """Bind facts to both scanner rules and the code that interprets their output."""
    digest = hashlib.sha256()
    inputs = [rule_path(name) for name in RULES]
    core = Path(__file__).resolve().parents[1] / "core"
    inputs.extend(
        core / name
        for name in (
            "scanner.py",
            "source.py",
            "presentation.py",
            "rules.py",
            "services.py",
            "config.py",
            "deployment.py",
            "compose.py",
            "storage.py",
            "databases.py",
            "maven.py",
            "java_inputs.py",
            "serialization.py",
            "contracts.py",
            "openapi_generation.py",
            "autooas.py",
            "topology.py",
            "code2dfd.py",
            "microfreshener.py",
            "resilience.py",
            "resolution.py",
            "messaging.py",
            "rest.py",
            "protobuf.py",
            "application.py",
            "coverage.py",
            "capabilities.py",
            "diagnostics.py",
            "models.py",
            "checks.py",
            "settings.py",
            "base_validator.py",
            "runner.py",
        )
    )
    inputs.extend(
        (
            Path(__file__).resolve().parents[2] / "toolchain.lock.json",
            core / "java_facts.py",
            core / "java_tools.py",
            core / "toolchain.py",
            core / "buf_contracts.py",
            core / "oasdiff.py",
        )
    )
    inputs.extend(
        (
            Path(__file__),
            Path(__file__).with_name("artifacts.py"),
            Path(__file__).with_name("java_dependencies.py"),
            Path(__file__).with_name("microfreshener.py"),
        )
    )
    inputs.extend(path for helper in JAVA_HELPERS for path in helper.sources(core.parents[1]))
    inputs.extend(sorted((Path(__file__).resolve().parents[1] / "logical_analysis").rglob("*.py")))
    for path in inputs:
        digest.update(path.name.encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def contained(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Artifact path escapes source directory")
    return path


@dataclass(slots=True)
class PreparedAnalysis:
    cache: ExtractionCache
    model: ApplicationModel
    affected: tuple[str, ...]
    changes: tuple[str, ...] | None
    source_fingerprint: str
    baseline_fingerprint: str | None
    rule_fingerprint: str
    baseline: Path | None
    sample: str = "local"
    source_revision: str = "local"
    contract_source: ContractSource = ContractSource.DECLARED

    @property
    def services(self) -> tuple[Service, ...]:
        return self.model.services

    @property
    def preparation_fingerprint(self) -> str:
        """Bind pillar identity to facts and input selection, as well as source bytes."""
        canonical = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()

    def validator_cache(self) -> ExtractionCache:
        """Adapt immutable model facts to existing validators without sharing mutable views."""
        cache = ExtractionCache(self.cache.target)
        cache.deployment_context = self.cache.deployment_context
        cache.scans.update(self.cache.scans)
        cache.java_inputs = self.model.java_inputs
        cache.architecture = self.model.architecture
        cache.resilience = self.model.resilience
        cache.declared_contracts = self.model.contracts
        cache.generated_contracts = self.model.generated_contracts
        cache.use_code2dfd = self.model.architecture is not None
        cache.java_services = self.services
        cache.java_fingerprint = tuple(i.fingerprint for i in self.model.java_inputs)
        cache.rest = self.model.rest
        cache.protobuf = self.model.protobuf
        cache.buf = self.model.buf
        cache.spec_coverage[cache.target] = self.model.contract_coverage
        graph: nx.DiGraph = nx.DiGraph()
        graph.add_nodes_from(s.name for s in self.model.services)
        graph.add_edges_from(self.model.edges)
        graph.graph["coverage"] = self.model.coverage
        graph.graph["capabilities"] = self.model.rest.capabilities
        graph.graph["calls"] = self.model.calls
        graph.graph["unresolved_calls"] = tuple(
            UnresolvedCall(c.file, c.line) for c in self.model.calls if c.destination is None
        )
        cache.graph = graph
        cache.specs[cache.target] = {c.service: c.decode() for c in self.model.contracts}
        cache.spec_paths[cache.target] = {c.service: c.paths for c in self.model.contracts}
        for contract in self.model.generated_contracts:
            if (
                self.contract_source is ContractSource.GENERATED
                or contract.service not in cache.specs[cache.target]
            ):
                cache.specs[cache.target][contract.service] = contract.decode()
                # Generated schemas are in-memory documents, with no source contract path.
                cache.spec_paths[cache.target][contract.service] = ()
        if self.baseline is not None:
            cache.spec_coverage[self.baseline] = self.model.baseline_contract_coverage
            cache.spec_paths[self.baseline] = {
                c.service: c.paths for c in self.model.baseline_contracts
            }
            cache.specs[self.baseline] = {
                c.service: c.decode() for c in self.model.baseline_contracts
            }
        cache.maven[cache.target] = tuple(
            (
                contained(cache.target, m.path),
                MavenProject(
                    group_id=m.group_id,
                    artifact_id=m.artifact_id,
                    packaging=m.packaging,
                    properties=MappingProxyType({}),
                    dependencies=m.dependencies,
                    plugins=m.plugins,
                ),
            )
            for m in self.model.modules
        )
        return cache

    def verify(self) -> None:
        from orchestrator.core.java_facts import verify_serializers

        with extraction_scope(self.cache):
            verify_serializers(self.cache.target, self.model.rest.dtos, self.services)
        verify_resilience(self.cache.target, self.services, self.model.rest, self.model.resilience)
        if self.cache.deployment_context is not None:
            self.cache.deployment_context.verify()
            if any(
                c not in self.model.coverage
                for c in context_coverage(self.cache.deployment_context)
            ):
                raise ValueError("Prepared deployment coverage is incomplete")
        if fingerprint(self.cache.target) != self.source_fingerprint:
            raise ValueError("Prepared source changed; rerun preparation")
        for operation in self.model.rest.operations:
            for source in operation.routing_sources:
                if source.line < operation.line or source_excerpt(
                    self.cache.target,
                    operation.file,
                    source.line,
                    operation.source,
                    end_line=source.line + len(source.content.splitlines()) - 1,
                ) != (source,):
                    raise ValueError("Prepared REST routing excerpt disagrees with its source")
        if rules_fingerprint() != self.rule_fingerprint:
            raise ValueError("Prepared rules changed; rerun preparation")
        if self.baseline is not None and fingerprint(self.baseline) != self.baseline_fingerprint:
            raise ValueError("Prepared baseline changed; rerun preparation")
        verify_generated(self.cache.target, self.model.generated_contracts, self.services)
        verify_java_inputs(self.cache.target, self.model.java_inputs, self.services)
        if self.model.architecture is not None:
            verify_architecture(
                self.cache.target,
                self.model.architecture,
                self.services,
                self.source_fingerprint,
                self.cache.deployment_context.fingerprint
                if self.cache.deployment_context
                else None,
            )
            if self.cache.deployment_context is not None:
                verify_binding_agreement(
                    self.model.architecture,
                    self.model.rest.clients,
                    self.services,
                    frozenset(s.root for s in self.cache.deployment_context.services),
                )
            expected = set(
                architecture_calls(self.model.architecture, self.services, self.model.rest)
            )
            actual = {c for c in self.model.calls if c.check_id == "code2dfd.http"}
            if expected != actual or any(
                issue not in self.model.coverage
                for issue in (
                    *self.model.architecture.coverage,
                    *architecture_call_coverage(
                        self.model.architecture, self.services, self.model.rest
                    ),
                )
            ):
                raise ValueError("Prepared Code2DFD graph evidence or coverage is inconsistent")
        elif any(c.check_id == "code2dfd.http" for c in self.model.calls):
            raise ValueError("Prepared Code2DFD calls lack engine evidence")
        if any(
            issue not in self.model.rest.coverage or issue not in self.model.coverage
            for inputs in self.model.java_inputs
            for issue in dependency_coverage(inputs)
        ):
            raise ValueError("Prepared Java dependency coverage is incomplete")
        if any(
            generation_coverage(c) not in self.model.contract_coverage
            for c in self.model.generated_contracts
        ):
            raise ValueError("Generated contract coverage is incomplete")
        if self.contract_source is ContractSource.GENERATED and not self.model.generated_contracts:
            raise ValueError("Generated selection lacks generated contracts")

    def to_dict(self) -> dict[str, Any]:
        from orchestrator.pipeline.artifacts import to_dict

        return to_dict(self)

    def save(self, path: Path) -> None:
        from orchestrator.pipeline.artifacts import save

        save(self, path)

    @classmethod
    def load(cls, path: Path, target: Path, baseline: Path | None = None) -> "PreparedAnalysis":
        from orchestrator.pipeline.artifacts import load

        return load(path, target, baseline)


def application_model(
    cache: ExtractionCache, services: tuple[Service, ...], baseline: Path | None
) -> ApplicationModel:
    """Snapshot extraction facts; mutable scanner caches stay in the legacy adapter."""
    if cache.graph is None or cache.protobuf is None or cache.rest is None:
        raise ValueError("Preparation is missing shared extraction facts")
    return ApplicationModel(
        architecture=cache.architecture,
        resilience=cache.resilience,
        java_inputs=cache.java_inputs or (),
        contract_coverage=cache.spec_coverage.get(cache.target, ()),
        baseline_contract_coverage=cache.spec_coverage.get(baseline, ()) if baseline else (),
        rest=cache.rest,
        protobuf=cache.protobuf,
        buf=cache.buf or BufFacts(),
        coverage=tuple(cache.graph.graph.get("coverage", ())),
        services=services,
        calls=tuple(cache.graph.graph["calls"]),
        contracts=tuple(
            ContractDocument.from_schema(s, d, cache.spec_paths.get(cache.target, {}).get(s, ()))
            for s, d in sorted(cache.specs.get(cache.target, {}).items())
        ),
        baseline_contracts=tuple(
            ContractDocument.from_schema(s, d, cache.spec_paths.get(baseline, {}).get(s, ()))
            for s, d in sorted(cache.specs.get(baseline, {}).items())
        )
        if baseline
        else (),
        modules=tuple(
            MavenModule(
                p.relative_to(cache.target).as_posix(),
                m.group_id,
                m.artifact_id,
                m.packaging,
                m.dependencies,
                m.plugins,
            )
            for p, m in cache.maven.get(cache.target, ())
        ),
    )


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
        tuple(projects(target))
        services = discover_services(target)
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
                read_config(target / selected_service.root)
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
                    config = read_config(roots[request.service])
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
        await asyncio.gather(*(run_semgrep(target, rule_path(rule)) for rule in RULES))
        cache.java_inputs = select_java_inputs(target, services, java_dependency_manifest)
        generated = (
            await generate_contracts(target, services, generation_manifest)
            if generation_manifest
            else ()
        )
        java = await extract_java(target, services)
        rest = extract_rest(target, services, java)
        cache.rest = with_java_facts(rest, java)
        cache.resilience = extract_resilience(target, services, java, cache.rest)
        cache.graph = await extract_topology(target, services, cache.rest, java)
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
        repository = OpenApiSpecRepository()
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
