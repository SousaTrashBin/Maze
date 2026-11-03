"""Invocation-scoped extraction reuse; no process-global stale source cache."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orchestrator.core.analysis.basis import AnalysisBasis
from orchestrator.core.tooling.execution import Execution

if TYPE_CHECKING:
    from collections.abc import Mapping

    import networkx as nx

    from orchestrator.core.application import ContractDocument
    from orchestrator.core.communication.http import RestExtraction
    from orchestrator.core.communication.resilience import ClientResilience
    from orchestrator.core.contracts.buf import BufFacts
    from orchestrator.core.contracts.generation import GeneratedContract
    from orchestrator.core.contracts.protobuf import ProtoBundle
    from orchestrator.core.coverage import CoverageIssue
    from orchestrator.core.discovery.deployment import DeploymentContext
    from orchestrator.core.discovery.inventory import ProjectInventory
    from orchestrator.core.discovery.maven import MavenProject
    from orchestrator.core.discovery.services import Service
    from orchestrator.core.integrations.code2dfd import ArchitectureExtraction
    from orchestrator.core.java.inputs import JavaAnalysisInputs
    from orchestrator.core.java.models import JavaFacts
    from orchestrator.core.tooling.semgrep import SemgrepScan


@dataclass(slots=True)
class ExtractionCache:
    target: Path
    execution: Execution = field(default_factory=Execution, kw_only=True)
    deployment_context: DeploymentContext | None = None
    analysis_basis: AnalysisBasis = AnalysisBasis.SOURCE
    scans: dict[str, SemgrepScan] = field(default_factory=dict)
    maven: dict[Path, tuple[tuple[Path, MavenProject], ...]] = field(default_factory=dict)
    inventories: dict[Path, ProjectInventory] = field(default_factory=dict)
    # Only ingestion enables reuse for its immutable captured root.
    configurations: dict[tuple[str, DeploymentContext | None], Mapping[str, str]] | None = field(
        default=None, kw_only=True
    )
    captured_hashes: Mapping[str, str] | None = field(default=None, kw_only=True)
    specs: dict[Path, dict[str, dict[str, Any]]] = field(default_factory=dict)
    spec_paths: dict[Path, dict[str, tuple[str, ...]]] = field(default_factory=dict)
    rest: RestExtraction | None = None
    protobuf: ProtoBundle | None = None
    buf: BufFacts | None = None
    spec_coverage: dict[Path, tuple[CoverageIssue, ...]] = field(default_factory=dict)
    graph: nx.DiGraph | None = None
    architecture: ArchitectureExtraction | None = None
    topology_failure: str | None = None
    resilience: tuple[ClientResilience, ...] = ()
    declared_contracts: tuple[ContractDocument, ...] = ()
    generated_contracts: tuple[GeneratedContract, ...] = ()
    java: JavaFacts | None = None
    witness_java: JavaFacts | None = None
    witness_java_files: frozenset[str] = frozenset()
    java_services: tuple[Service, ...] = ()
    java_inputs: tuple[JavaAnalysisInputs, ...] | None = None
    java_fingerprint: tuple[str, ...] = ()
    java_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    rest_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    graph_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    scan_locks: dict[str, asyncio.Lock] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.target = self.target.resolve()

    def verify_java_context(self) -> None:
        """Validate live inputs or captured metadata before reusing Java facts."""
        if self.java_inputs is not None:
            from orchestrator.core.java.inputs import verify_inputs

            if self.captured_hashes is None:
                verify_inputs(self.target, self.java_inputs, self.java_services)
            elif tuple(i.service for i in self.java_inputs) != tuple(
                service.name for service in self.java_services
            ):
                raise ValueError("Java source service inventory is inconsistent")
            if self.java_fingerprint and self.java_fingerprint != tuple(
                i.fingerprint for i in self.java_inputs
            ):
                raise ValueError("Cached Java resolution context changed; rerun extraction")


def current_cache(cache: ExtractionCache | None = None) -> ExtractionCache | None:
    """Only explicit ingestion state is used; pillars never acquire extraction state."""
    return cache
