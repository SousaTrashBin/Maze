"""Prepared facts, compatibility adapters and source-bound verification."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.application import ApplicationModel, ContractDocument, MavenModule
from orchestrator.core.communication.resilience import verify_resilience
from orchestrator.core.communication.topology import architecture_call_coverage, architecture_calls
from orchestrator.core.contracts.buf import BufFacts
from orchestrator.core.contracts.generation import (
    ContractSource,
    generation_coverage,
    verify_generated,
)
from orchestrator.core.discovery.deployment import context_coverage
from orchestrator.core.discovery.services import Service
from orchestrator.core.integrations.code2dfd import verify_architecture, verify_binding_agreement
from orchestrator.core.java.inputs import dependency_coverage
from orchestrator.core.source import source_excerpt
from orchestrator.pipeline.preparation.identity import fingerprint, rules_fingerprint
from orchestrator.pipeline.preparation.java_dependencies import verify_java_inputs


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

    def analysis_context(self) -> AnalysisContext:
        cache = ExtractionCache(self.cache.target, deployment_context=self.cache.deployment_context)
        cache.scans.update(self.cache.scans)
        cache.java_inputs = self.model.java_inputs
        cache.java_services = self.model.services
        cache.java_fingerprint = tuple(i.fingerprint for i in self.model.java_inputs)
        return AnalysisContext(
            cache, self.model, self.baseline, self.contract_source is ContractSource.GENERATED
        )

    def validator_cache(self) -> ExtractionCache:
        """Compatibility entrypoint for existing path-based consumers."""
        return self.analysis_context().legacy_cache()

    def verify(self) -> None:
        from orchestrator.core.java.extraction import verify_serializers

        verify_serializers(
            self.cache.target,
            self.model.rest.dtos,
            self.services,
            cache=self.cache,
            endpoints=self.model.rest.endpoints,
        )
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
        from orchestrator.pipeline.artifacts.preparation import to_dict

        return to_dict(self)

    def save(self, path: Path) -> None:
        from orchestrator.pipeline.artifacts.preparation import save

        save(self, path)

    @classmethod
    def load(cls, path: Path, target: Path, baseline: Path | None = None) -> "PreparedAnalysis":
        from orchestrator.pipeline.artifacts.preparation import load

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
