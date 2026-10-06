"""Invocation-scoped extraction reuse; no process-global stale source cache."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator

    import networkx as nx

    from orchestrator.core.buf_contracts import BufFacts
    from orchestrator.core.coverage import CoverageIssue
    from orchestrator.core.java_facts import JavaFacts
    from orchestrator.core.maven import MavenProject
    from orchestrator.core.protobuf import ProtoBundle
    from orchestrator.core.rest import RestExtraction
    from orchestrator.core.scanner import SemgrepScan
    from orchestrator.core.services import Service


@dataclass(slots=True)
class ExtractionCache:
    target: Path
    scans: dict[str, SemgrepScan] = field(default_factory=dict)
    maven: dict[Path, tuple[tuple[Path, MavenProject], ...]] = field(default_factory=dict)
    specs: dict[Path, dict[str, dict[str, Any]]] = field(default_factory=dict)
    rest: RestExtraction | None = None
    protobuf: ProtoBundle | None = None
    buf: BufFacts | None = None
    spec_coverage: dict[Path, tuple[CoverageIssue, ...]] = field(default_factory=dict)
    graph: nx.DiGraph | None = None
    java: JavaFacts | None = None
    java_services: tuple[Service, ...] = ()
    java_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    rest_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    graph_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    scan_locks: dict[str, asyncio.Lock] = field(default_factory=dict)


CURRENT_EXTRACTION: ContextVar[ExtractionCache | None] = ContextVar("extraction", default=None)


@contextmanager
def extraction_scope(cache: ExtractionCache) -> Iterator[None]:
    token = CURRENT_EXTRACTION.set(cache)
    try:
        yield
    finally:
        CURRENT_EXTRACTION.reset(token)
