"""Invocation-scoped extraction reuse; no process-global stale source cache."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.tooling.execution import Execution, execution_scope, verify_timing_location

if TYPE_CHECKING:
    from collections.abc import Iterator

    import networkx as nx

    from orchestrator.core.application import ContractDocument
    from orchestrator.core.communication.http import RestExtraction
    from orchestrator.core.communication.resilience import ClientResilience
    from orchestrator.core.contracts.buf import BufFacts
    from orchestrator.core.contracts.generation import GeneratedContract
    from orchestrator.core.contracts.protobuf import ProtoBundle
    from orchestrator.core.coverage import CoverageIssue
    from orchestrator.core.discovery.deployment import DeploymentContext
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
    scans: dict[str, SemgrepScan] = field(default_factory=dict)
    maven: dict[Path, tuple[tuple[Path, MavenProject], ...]] = field(default_factory=dict)
    specs: dict[Path, dict[str, dict[str, Any]]] = field(default_factory=dict)
    spec_paths: dict[Path, dict[str, tuple[str, ...]]] = field(default_factory=dict)
    rest: RestExtraction | None = None
    protobuf: ProtoBundle | None = None
    buf: BufFacts | None = None
    spec_coverage: dict[Path, tuple[CoverageIssue, ...]] = field(default_factory=dict)
    graph: nx.DiGraph | None = None
    use_code2dfd: bool | None = None
    extraction_mode: ExtractionMode = ExtractionMode.RESEARCH
    generation_manifest: Path | None = None
    generate_providers: bool | None = None
    providers_ready: bool = False
    provider_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    architecture: ArchitectureExtraction | None = None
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

    @property
    def architecture_enabled(self) -> bool:
        return (
            self.use_code2dfd
            if self.use_code2dfd is not None
            else self.extraction_mode is ExtractionMode.RESEARCH
        )

    def verify_java_context(self) -> None:
        """Cached derived facts must not hide changed dependency or source inputs."""
        if self.java_inputs is not None:
            from orchestrator.core.java.inputs import verify_inputs

            verify_inputs(self.target, self.java_inputs, self.java_services)
            if self.java_fingerprint and self.java_fingerprint != tuple(
                i.fingerprint for i in self.java_inputs
            ):
                raise ValueError("Cached Java resolution context changed; rerun extraction")


CURRENT_EXTRACTION: ContextVar[ExtractionCache | None] = ContextVar("extraction", default=None)


def current_cache(cache: ExtractionCache | None = None) -> ExtractionCache | None:
    """Explicit state takes precedence; ambient state supports existing callers."""
    return cache if cache is not None else CURRENT_EXTRACTION.get()


@contextmanager
def extraction_scope(cache: ExtractionCache) -> Iterator[None]:
    verify_timing_location(cache.target)
    token = CURRENT_EXTRACTION.set(cache)
    try:
        with execution_scope(cache.execution):
            yield
    finally:
        CURRENT_EXTRACTION.reset(token)
