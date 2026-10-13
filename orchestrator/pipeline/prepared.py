"""Prepared facts, compatibility adapters and source-bound verification."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

import networkx as nx

from orchestrator.core.application import ApplicationModel, ContractDocument, MavenModule
from orchestrator.core.buf_contracts import BufFacts
from orchestrator.core.cache import ExtractionCache, extraction_scope
from orchestrator.core.code2dfd import (
    verify_architecture,
    verify_binding_agreement,
)
from orchestrator.core.deployment import context_coverage
from orchestrator.core.java_inputs import dependency_coverage
from orchestrator.core.maven import MavenProject
from orchestrator.core.openapi_generation import (
    ContractSource,
    generation_coverage,
    verify_generated,
)
from orchestrator.core.resilience import verify_resilience
from orchestrator.core.services import Service
from orchestrator.core.source import source_excerpt
from orchestrator.core.topology import (
    UnresolvedCall,
    architecture_call_coverage,
    architecture_calls,
)
from orchestrator.pipeline.identity import contained, fingerprint, rules_fingerprint
from orchestrator.pipeline.java_dependencies import verify_java_inputs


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
    """Snapshot extraction facts; mutable scanner caches stay in the invocation-scoped adapter."""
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
