"""Immutable, portable facts shared by independent static analysis pillars.

Contracts are canonical JSON documents: consumers decode their own copy at the
schema boundary, so one analyzer cannot mutate another analyzer's inputs.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from orchestrator.core.communication.operation_flow import FlowFacts
    from orchestrator.core.communication.resilience import ClientResilience
    from orchestrator.core.communication.routing import RouteTrace
    from orchestrator.core.contracts.generation import GeneratedContract

from orchestrator.core.communication.http import RestExtraction
from orchestrator.core.communication.topology import ServiceCall
from orchestrator.core.contracts.buf import BufFacts
from orchestrator.core.contracts.protobuf import ProtoBundle
from orchestrator.core.coverage import CoverageIssue
from orchestrator.core.discovery.declarations import DeclarationFact
from orchestrator.core.discovery.health import HealthInventory
from orchestrator.core.discovery.maven import MavenDependency, MavenPlugin
from orchestrator.core.discovery.observability import ObservabilityInventory
from orchestrator.core.discovery.service_size import ServiceSize
from orchestrator.core.discovery.services import Service
from orchestrator.core.integrations.code2dfd import ArchitectureExtraction
from orchestrator.core.java.inputs import JavaAnalysisInputs
from orchestrator.core.java.models import JavaEndpoint, JavaFacts
from orchestrator.core.persistence.databases import DatabaseExtraction
from orchestrator.core.results import Violation

if TYPE_CHECKING:
    from orchestrator.core.discovery.deployment import DeploymentContext
    from orchestrator.core.discovery.inventory import BuildModule


@dataclass(frozen=True, slots=True)
class ContractDocument:
    service: str
    document: str
    paths: tuple[str, ...] = ()

    @classmethod
    def from_schema(
        cls, service: str, schema: dict[str, Any], paths: tuple[str, ...] = ()
    ) -> ContractDocument:
        return cls(service, json.dumps(schema, sort_keys=True, separators=(",", ":")), paths)

    def decode(self) -> dict[str, Any]:
        value: dict[str, Any] = json.loads(self.document)
        return value


@dataclass(frozen=True, slots=True)
class MavenModule:
    path: str
    group_id: str
    artifact_id: str
    packaging: str
    dependencies: tuple[MavenDependency, ...]
    plugins: tuple[MavenPlugin, ...]


@dataclass(frozen=True, slots=True)
class ProtoDeclarationFact:
    file: str
    has_syntax: bool
    has_package: bool
    has_java_package: bool
    java_service: bool


@dataclass(frozen=True, slots=True)
class ApplicationModel:
    services: tuple[Service, ...]
    calls: tuple[ServiceCall, ...]
    contracts: tuple[ContractDocument, ...]
    modules: tuple[MavenModule, ...]
    rest: RestExtraction
    protobuf: ProtoBundle
    buf: BufFacts = BufFacts()
    baseline_contracts: tuple[ContractDocument, ...] = ()
    coverage: tuple[CoverageIssue, ...] = ()
    contract_coverage: tuple[CoverageIssue, ...] = ()
    baseline_contract_coverage: tuple[CoverageIssue, ...] = ()
    generated_contracts: tuple[GeneratedContract, ...] = ()
    baseline_generated_contracts: tuple[GeneratedContract, ...] = ()
    java_inputs: tuple[JavaAnalysisInputs, ...] = ()
    architecture: ArchitectureExtraction | None = None
    source_files: Mapping[str, str] = field(default_factory=dict)
    source_hashes: Mapping[str, str] = field(default_factory=dict)
    configuration: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    databases: DatabaseExtraction = DatabaseExtraction((), ())
    hardcoded_endpoints: tuple[Violation, ...] = ()
    routing: tuple[RouteTrace, ...] = ()
    resilience: tuple[ClientResilience, ...] = ()
    declarations: tuple[DeclarationFact, ...] = ()
    health: HealthInventory = HealthInventory()
    service_sizes: tuple[ServiceSize, ...] = ()
    observability: ObservabilityInventory = ObservabilityInventory()
    endpoint_coverage: tuple[CoverageIssue, ...] = ()
    provider_endpoints: tuple[JavaEndpoint, ...] = ()
    java: JavaFacts = JavaFacts()
    proto_declarations: tuple[ProtoDeclarationFact, ...] = ()
    deployment: DeploymentContext | None = None
    baseline_present: bool = False
    # Baseline services, Java, REST and provider facts for revision-to-revision operation flow.
    baseline_flow: FlowFacts | None = None
    provider_failure: str | None = None
    buf_failure: str | None = None
    topology_failure: str | None = None
    extraction_failure: str | None = None
    ingestion_failures: tuple[str, ...] = ()
    application_inventory: tuple[BuildModule, ...] = ()
    source_fingerprint: str = ""
    baseline_fingerprint: str | None = None
    baseline_revision: str | None = None
    rule_fingerprint: str = ""
    source_revision: str = "unknown"
    target_name: str = "application"
    tool_versions: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "source_files", MappingProxyType(dict(self.source_files)))
        object.__setattr__(self, "source_hashes", MappingProxyType(dict(self.source_hashes)))
        object.__setattr__(
            self,
            "configuration",
            MappingProxyType(
                {
                    name: MappingProxyType(dict(values))
                    for name, values in self.configuration.items()
                }
            ),
        )
        object.__setattr__(self, "tool_versions", MappingProxyType(dict(self.tool_versions)))

    @property
    def edges(self) -> tuple[tuple[str, str], ...]:
        return tuple(sorted({(c.source, c.destination) for c in self.calls if c.destination}))
