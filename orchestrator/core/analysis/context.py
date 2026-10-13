"""Lazy invocation inputs; prepared model facts take precedence over mutable caches."""

from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

import networkx as nx

from orchestrator.core.analysis.base_validator import TargetPath
from orchestrator.core.analysis.cache import ExtractionCache, current_cache
from orchestrator.core.application import ApplicationModel, ContractDocument
from orchestrator.core.communication.http import RestExtraction, rest_facts
from orchestrator.core.communication.topology import UnresolvedCall, extract_topology
from orchestrator.core.contracts.buf import BufFacts, extract_buf
from orchestrator.core.contracts.generation import GeneratedContract
from orchestrator.core.contracts.openapi_repository import OpenApiSpecRepository
from orchestrator.core.coverage import CoverageIssue
from orchestrator.core.discovery.config import read_config
from orchestrator.core.discovery.deployment import DeploymentContext
from orchestrator.core.discovery.maven import MavenProject, projects
from orchestrator.core.discovery.services import Service, discover_services
from orchestrator.core.java.models import JavaEndpoint
from orchestrator.core.persistence.databases import DatabaseExtraction, extract_databases
from orchestrator.core.source import contained, rule_path
from orchestrator.core.tooling.semgrep import SemgrepScan, run_semgrep


@dataclass(frozen=True, slots=True)
class ContractFacts:
    specs: dict[str, dict[str, Any]]
    paths: dict[str, tuple[str, ...]]
    coverage: tuple[CoverageIssue, ...]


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
        if self.model is not None and root in {self.target, self.baseline}:
            current = root == self.target
            documents = self.model.contracts if current else self.model.baseline_contracts
            specs = {c.service: c.decode() for c in documents}
            paths = {c.service: c.paths for c in documents}
            if current:
                for contract in self.model.generated_contracts:
                    if self.prefer_generated or contract.service not in specs:
                        specs[contract.service] = contract.decode()
                        paths[contract.service] = ()
            return ContractFacts(
                specs,
                paths,
                self.model.contract_coverage if current else self.model.baseline_contract_coverage,
            )
        repository = OpenApiSpecRepository(cache=self.cache)
        specs = repository.load(root)
        return ContractFacts(specs, repository.paths, repository.coverage)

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
        cache = ExtractionCache(self.target, deployment_context=self.cache.deployment_context)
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
