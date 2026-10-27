"""Lazy invocation inputs; prepared model facts take precedence over mutable caches."""

from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

import networkx as nx

from orchestrator.core.analysis.base_validator import TargetPath
from orchestrator.core.analysis.cache import ExtractionCache, current_cache
from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.application import ApplicationModel, ContractDocument
from orchestrator.core.communication.http import RestExtraction, rest_facts
from orchestrator.core.communication.topology import UnresolvedCall, extract_topology
from orchestrator.core.contracts.buf import BufFacts, extract_buf
from orchestrator.core.contracts.generation import (
    ContractSource,
    GeneratedContract,
    GenerationEngine,
    generate_contracts,
    generation_coverage,
    generation_requests,
    generation_selection_coverage,
    verify_generated,
    verify_generation_context,
)
from orchestrator.core.contracts.openapi_repository import OpenApiSpecRepository
from orchestrator.core.contracts.openapi_schema import effective_operation_paths
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.config import read_config
from orchestrator.core.discovery.deployment import DeploymentContext
from orchestrator.core.discovery.maven import MavenProject, projects
from orchestrator.core.discovery.services import Service, discover_services
from orchestrator.core.java.models import JavaEndpoint
from orchestrator.core.persistence.databases import DatabaseExtraction, extract_databases
from orchestrator.core.source import contained, rule_path
from orchestrator.core.tooling.semgrep import SemgrepScan, run_semgrep


@dataclass(frozen=True, slots=True)
class ContractSelection:
    service: str
    source: ContractSource
    engine: GenerationEngine | None = None


@dataclass(frozen=True, slots=True)
class ContractFacts:
    specs: dict[str, dict[str, Any]]
    paths: dict[str, tuple[str, ...]]
    coverage: tuple[CoverageIssue, ...]
    selections: tuple[ContractSelection, ...] = ()


def model_graph(model: ApplicationModel) -> nx.DiGraph:
    graph: nx.DiGraph = nx.DiGraph()
    graph.add_nodes_from(s.name for s in model.services)
    graph.add_edges_from(model.edges)
    graph.graph.update(
        coverage=model.coverage,
        capabilities=model.rest.capabilities,
        calls=model.calls,
        unresolved_calls=tuple(
            UnresolvedCall(c.file, c.line) for c in model.calls if c.destination is None
        ),
    )
    return graph


@dataclass(slots=True)
class AnalysisContext:
    cache: ExtractionCache
    model: ApplicationModel | None = None
    baseline: Path | None = None
    prefer_generated: bool = False
    has_extraction_context: bool = True
    _model_graph: nx.DiGraph | None = field(default=None, init=False)
    contract_source: ContractSource = ContractSource.AUTO

    @property
    def target(self) -> Path:
        return self.cache.target

    @classmethod
    def for_target(cls, target: TargetPath) -> "AnalysisContext":
        root = Path(target).resolve()
        cache = current_cache()
        if cache is not None and cache.target == root:
            return cls(cache)
        return cls(ExtractionCache(root), has_extraction_context=False)

    @property
    def deployment(self) -> DeploymentContext | None:
        return self.cache.deployment_context

    @property
    def java_services(self) -> tuple[Service, ...]:
        return self.model.services if self.model else self.cache.java_services

    @property
    def contract_coverage(self) -> tuple[CoverageIssue, ...]:
        return (
            self.model.contract_coverage
            if self.model
            else self.cache.spec_coverage.get(self.target, ())
        )

    @property
    def provider_selection_failure(self) -> str | None:
        if any(c.reason is CoverageReason.MISSING_GENERATION_INPUT for c in self.contract_coverage):
            return "Required provider generation selections are missing or unresolved; available documentation findings are retained."
        return None

    @property
    def provider_endpoints(self) -> tuple[JavaEndpoint, ...]:
        rest = self.model.rest if self.model else self.cache.rest
        return rest.endpoints if rest is not None else ()

    def services(self) -> tuple[Service, ...]:
        return (
            self.model.services if self.model else discover_services(self.target, cache=self.cache)
        )

    def config(self, directory: Path) -> dict[str, str]:
        return read_config(directory, cache=self.cache)

    def modules(self) -> tuple[tuple[Path, MavenProject], ...]:
        if self.model is None:
            return tuple(projects(self.target, cache=self.cache))
        return tuple(
            (
                contained(self.target, m.path),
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

    async def scan(self, rule: str) -> SemgrepScan:
        return await run_semgrep(self.target, rule_path(rule), cache=self.cache)

    async def databases(self) -> DatabaseExtraction:
        return await extract_databases(self.target, self.services(), cache=self.cache)

    async def rest(self) -> RestExtraction:
        if self.model is not None:
            self.cache.verify_java_context()
            return self.model.rest
        return await rest_facts(self.target, cache=self.cache)

    async def ensure_providers(self) -> None:
        """Acquire provider evidence once without making infrastructure checks prepare it."""
        if self.model is not None:
            return
        async with self.cache.provider_lock:
            self.cache.verify_java_context()
            if self.cache.providers_ready:
                verify_generated(
                    self.target, self.cache.generated_contracts, self.services(), cache=self.cache
                )
                return
            if self.cache.generation_manifest is not None:
                _, requests = generation_requests(
                    self.target, self.services(), self.cache.generation_manifest
                )
                verify_generation_context(self.target, self.services(), requests, self.cache)
            await self.rest()
            repository = OpenApiSpecRepository(cache=self.cache)
            schemas = repository.load(self.target)
            self.cache.declared_contracts = tuple(
                ContractDocument.from_schema(s, d, repository.paths.get(s, ()))
                for s, d in sorted(schemas.items())
            )
            enabled = (
                self.cache.generate_providers
                if self.cache.generate_providers is not None
                else self.cache.extraction_mode is ExtractionMode.RESEARCH
            )
            if self.cache.generation_manifest or enabled:
                self.cache.generated_contracts = await generate_contracts(
                    self.target, self.services(), self.cache.generation_manifest, cache=self.cache
                )
                coverage = tuple(generation_coverage(c) for c in self.cache.generated_contracts)
                coverage = (
                    *coverage,
                    *generation_selection_coverage(
                        self.services(),
                        frozenset(c.service for c in self.cache.generated_contracts),
                        self.cache,
                    ),
                )
                self.cache.spec_coverage[self.target] = (
                    *self.cache.spec_coverage.get(self.target, ()),
                    *coverage,
                )
            if (
                self.contract_source is ContractSource.GENERATED
                and not self.cache.generated_contracts
            ):
                raise ValueError(
                    "Generated contract selection lacks reviewed generated provider evidence"
                )
            self.cache.providers_ready = True

    async def provider_contracts(self) -> ContractFacts:
        await self.ensure_providers()
        return self.contracts(self.target)

    async def provider_inventory(self) -> tuple[JavaEndpoint, ...]:
        """Generated routes own inventory; native facts retain routing/response witnesses."""
        await self.ensure_providers()
        rest = await self.rest()
        if self.cache.extraction_mode is ExtractionMode.NATIVE:
            return rest.endpoints
        generated = {
            c.service: c for c in self.generated_contracts if c.engine is GenerationEngine.AUTOOAS
        }
        endpoints = [e for e in rest.endpoints if e.service not in generated]
        for service, contract in generated.items():
            document = contract.decode()
            for operation in contract.operations:
                item = document["paths"][operation.path]
                paths, unknown = effective_operation_paths(
                    document, operation.path, item, item[operation.method.lower()]
                )
                witnesses = [
                    e
                    for e in rest.endpoints
                    if (e.service, e.file, e.line) == (service, operation.file, operation.line)
                ]
                witness = witnesses[0] if len(witnesses) == 1 else None
                endpoints.append(
                    JavaEndpoint(
                        service,
                        operation.file,
                        operation.line,
                        tuple(sorted(paths)),
                        witness.versioned if witness else False,
                        unknown or witness is None or witness.uncertain,
                        (operation.method,),
                    )
                )
        return tuple(dict.fromkeys(endpoints))

    async def graph(self) -> nx.DiGraph:
        async with self.cache.graph_lock:
            self.cache.verify_java_context()
            if self.model is not None:
                if self._model_graph is None:
                    self._model_graph = model_graph(self.model)
                return self._model_graph
            if self.cache.graph is None:
                self.cache.graph = await extract_topology(self.target, cache=self.cache)
            return self.cache.graph

    @property
    def declared_contracts(self) -> tuple[ContractDocument, ...]:
        return self.model.contracts if self.model else self.cache.declared_contracts

    @property
    def generated_contracts(self) -> tuple[GeneratedContract, ...]:
        return self.model.generated_contracts if self.model else self.cache.generated_contracts

    def contracts(self, directory: TargetPath) -> ContractFacts:
        root = Path(directory).resolve()
        if (self.model is not None and root in {self.target, self.baseline}) or (
            root == self.target and self.cache.providers_ready
        ):
            current = root == self.target
            documents = (
                self.declared_contracts
                if current
                else self.model.baseline_contracts
                if self.model
                else ()
            )
            specs = {c.service: c.decode() for c in documents}
            paths = {c.service: c.paths for c in documents}
            selections = {
                c.service: ContractSelection(c.service, ContractSource.DECLARED) for c in documents
            }
            generated = (
                self.generated_contracts
                if current
                else self.model.baseline_generated_contracts
                if self.model
                else ()
            )
            if generated:
                for contract in generated:
                    if (
                        self.prefer_generated
                        or self.contract_source is ContractSource.GENERATED
                        or (
                            self.contract_source is ContractSource.AUTO
                            and self.cache.extraction_mode is ExtractionMode.RESEARCH
                            and contract.engine is GenerationEngine.AUTOOAS
                        )
                        or contract.service not in specs
                    ):
                        specs[contract.service] = contract.decode()
                        paths[contract.service] = ()
                        selections[contract.service] = ContractSelection(
                            contract.service, ContractSource.GENERATED, contract.engine
                        )
            return ContractFacts(
                specs,
                paths,
                self.contract_coverage
                if current
                else (
                    *self.model.baseline_contract_coverage,
                    *(generation_coverage(c) for c in self.model.baseline_generated_contracts),
                )
                if self.model
                else (),
                tuple(selections[s] for s in sorted(selections)),
            )
        repository = OpenApiSpecRepository(cache=self.cache)
        specs = repository.load(root)
        return ContractFacts(
            specs,
            repository.paths,
            repository.coverage,
            tuple(ContractSelection(s, ContractSource.DECLARED) for s in sorted(specs)),
        )

    async def buf(self, baseline: Path | None = None) -> BufFacts:
        facts = self.model.buf if self.model else self.cache.buf
        if facts is not None:
            return facts
        facts = await extract_buf(self.target, self.services())
        if baseline is not None:
            old = await extract_buf(baseline, discover_services(baseline, cache=self.cache))
            facts = replace(
                facts, baseline_images=old.images, coverage=(*facts.coverage, *old.coverage)
            )
        return facts

    def legacy_cache(self) -> ExtractionCache:
        """Provide detached model views only for existing path-based extensions."""
        if self.model is None:
            return self.cache
        model = self.model
        cache = ExtractionCache(
            self.target,
            execution=self.cache.execution,
            deployment_context=self.cache.deployment_context,
            extraction_mode=self.cache.extraction_mode,
            providers_ready=True,
        )
        cache.scans.update(self.cache.scans)
        cache.java_inputs = model.java_inputs
        cache.java_services = model.services
        cache.java_fingerprint = tuple(i.fingerprint for i in model.java_inputs)
        cache.architecture = model.architecture
        cache.use_code2dfd = model.architecture is not None
        cache.resilience = model.resilience
        cache.declared_contracts = model.contracts
        cache.generated_contracts = model.generated_contracts
        cache.rest = model.rest
        cache.protobuf = model.protobuf
        cache.buf = model.buf
        cache.graph = model_graph(model)
        for root in (self.target, self.baseline):
            if root is not None:
                facts = self.contracts(root)
                cache.specs[root] = facts.specs
                cache.spec_paths[root] = facts.paths
                cache.spec_coverage[root] = facts.coverage
        cache.maven[self.target] = self.modules()
        return cache
