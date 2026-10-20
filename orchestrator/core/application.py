"""Immutable, portable facts shared by independent static analysis pillars.

Contracts are canonical JSON documents: consumers decode their own copy at the
schema boundary, so one analyzer cannot mutate another analyzer's inputs.
"""

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from orchestrator.core.contracts.generation import GeneratedContract

from orchestrator.core.communication.http import RestExtraction
from orchestrator.core.communication.resilience import ClientResilience
from orchestrator.core.communication.topology import ServiceCall
from orchestrator.core.contracts.buf import BufFacts
from orchestrator.core.contracts.protobuf import ProtoBundle
from orchestrator.core.coverage import CoverageIssue
from orchestrator.core.discovery.maven import MavenDependency, MavenPlugin
from orchestrator.core.discovery.services import Service
from orchestrator.core.integrations.code2dfd import ArchitectureExtraction
from orchestrator.core.java.inputs import JavaAnalysisInputs


@dataclass(frozen=True, slots=True)
class ContractDocument:
    service: str
    document: str
    paths: tuple[str, ...] = ()

    @classmethod
    def from_schema(
        cls, service: str, schema: dict[str, Any], paths: tuple[str, ...] = ()
    ) -> "ContractDocument":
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
    generated_contracts: tuple["GeneratedContract", ...] = ()
    baseline_generated_contracts: tuple["GeneratedContract", ...] = ()
    java_inputs: tuple[JavaAnalysisInputs, ...] = ()
    architecture: ArchitectureExtraction | None = None
    resilience: tuple[ClientResilience, ...] = ()

    @property
    def edges(self) -> tuple[tuple[str, str], ...]:
        return tuple(sorted({(c.source, c.destination) for c in self.calls if c.destination}))
