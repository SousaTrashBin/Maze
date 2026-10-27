"""Static service-call extraction shared by all analysis pillars.

Only service identities and source locations leave this boundary. Configuration
values and raw URL literals are deliberately excluded from extracted facts.
"""

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import networkx as nx

from orchestrator.core.analysis.base_validator import TargetPath
from orchestrator.core.analysis.cache import ExtractionCache, current_cache
from orchestrator.core.communication.http import RestExtraction, extract_rest, with_java_facts
from orchestrator.core.communication.messaging import bind_messages
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.compose import read_compose
from orchestrator.core.discovery.config import read_config
from orchestrator.core.discovery.resolution import ServiceResolver
from orchestrator.core.discovery.services import Service, discover_services, owner, service_aliases
from orchestrator.core.integrations.code2dfd import (
    ArchitectureExtraction,
    ArchitectureOrigin,
    FlowKind,
    LocationScope,
    extract_code2dfd,
)
from orchestrator.core.java.extraction import extract_java
from orchestrator.core.java.models import JavaFacts, JavaResponseKind
from orchestrator.core.source import rule_path
from orchestrator.core.tooling.semgrep import run_semgrep


@dataclass(frozen=True, slots=True)
class UnresolvedCall:
    file: Path
    line: int


class CommunicationKind(StrEnum):
    SYNCHRONOUS_HTTP = "SYNCHRONOUS_HTTP"
    REACTIVE_HTTP = "REACTIVE_HTTP"
    ASYNCHRONOUS_MESSAGE = "ASYNCHRONOUS_MESSAGE"
    UNKNOWN = "UNKNOWN"


class ExecutionCondition(StrEnum):
    UNKNOWN = "UNKNOWN"


class CallOrigin(StrEnum):
    NATIVE = "native"
    CODE2DFD = "code2dfd"
    SUPPLIED_BINDING = "code2dfd_binding_supplied"


@dataclass(frozen=True, slots=True)
class ServiceCall:
    """A statically recognized call, including unresolved local destinations."""

    source: str
    destination: str | None
    file: Path
    line: int
    check_id: str
    communication: CommunicationKind = CommunicationKind.UNKNOWN
    condition: ExecutionCondition = ExecutionCondition.UNKNOWN
    origin: CallOrigin = CallOrigin.NATIVE


def architecture_calls(
    facts: ArchitectureExtraction, services: tuple[Service, ...], rest: RestExtraction
) -> tuple[ServiceCall, ...]:
    """Owned HTTP flows require source-site and destination evidence, not full contracts."""
    supported = (
        {(c.source, c.file, c.line, c.destination) for c in rest.clients}
        | {(c.source, c.file, c.line, c.destination) for c in rest.operations}
        | {(c.source, c.file, c.line, c.destination) for c in rest.destination_witnesses}
    )
    return tuple(
        dict.fromkeys(
            ServiceCall(
                flow.source,
                flow.destination,
                Path(location.file),
                location.line,
                "code2dfd.http",
                CommunicationKind.SYNCHRONOUS_HTTP
                if any(
                    w.file == location.file and w.line == location.line
                    for w in rest.destination_witnesses
                )
                else CommunicationKind.UNKNOWN,
                origin=CallOrigin.SUPPLIED_BINDING
                if flow.origin is ArchitectureOrigin.SUPPLIED_BINDING
                else CallOrigin.CODE2DFD,
            )
            for flow in facts.flows
            for location in flow.locations
            if flow.kind is FlowKind.HTTP
            and location.scope is LocationScope.CALL
            and flow.source is not None
            and location.line > 0
            and Path(location.file).suffix == ".java"
            and owner(location.file, services) == flow.source
            and (flow.source, location.file, location.line, flow.destination) in supported
        )
    )


def architecture_call_coverage(
    facts: ArchitectureExtraction, services: tuple[Service, ...], rest: RestExtraction
) -> tuple[CoverageIssue, ...]:
    admitted = {
        (c.source, c.file.as_posix(), c.line, c.destination)
        for c in architecture_calls(facts, services, rest)
    }
    return tuple(
        dict.fromkeys(
            CoverageIssue(
                CoverageReason.UNSUPPORTED,
                location.file,
                location.line,
                "Code2DFD HTTP relationship lacks a qualified source HTTP site and destination; retained as research evidence without an application-call edge.",
            )
            for flow in facts.flows
            for location in flow.locations
            if flow.kind is FlowKind.HTTP
            and (flow.source, location.file, location.line, flow.destination) not in admitted
        )
    )


async def extract_topology(
    target_dir: TargetPath,
    inventory: tuple[Service, ...] | None = None,
    rest: RestExtraction | None = None,
    java: JavaFacts | None = None,
    *,
    cache: ExtractionCache | None = None,
) -> nx.DiGraph:
    """Extract one topology with provenance without executing target code."""
    target = Path(target_dir).resolve()
    cache = current_cache(cache)
    if cache is None or cache.target != target:
        cache = ExtractionCache(target)
    if inventory is None:
        inventory = discover_services(target, cache=cache)
    services = {service.name: target / service.root for service in inventory}
    resolver = ServiceResolver(
        {name: read_config(path, cache=cache) for name, path in services.items()},
        aliases=service_aliases(target, inventory),
        blocked_aliases=frozenset(s.name for s in read_compose(target).services if s.root is None),
        cache=cache,
    )
    graph: nx.DiGraph = nx.DiGraph()
    graph.add_nodes_from(services)
    scan = await run_semgrep(target, rule_path("graph-rules.yml"), cache=cache)
    calls: list[ServiceCall] = []
    unresolved: list[UnresolvedCall] = []
    coverage: list[CoverageIssue] = []
    java = await extract_java(target, inventory, cache=cache) if java is None else java
    rest = with_java_facts(
        extract_rest(target, inventory, java, cache=cache) if rest is None else rest, java
    )
    graph.graph["capabilities"] = rest.capabilities
    coverage.extend(rest.coverage)
    for binding in rest.clients:
        calls.append(
            ServiceCall(
                binding.source,
                binding.destination,
                Path(binding.file),
                binding.line,
                binding.check_id,
            )
        )
    for operation in rest.operations:
        if operation.response_kind is JavaResponseKind.CALL:
            calls.append(
                ServiceCall(
                    operation.source,
                    operation.destination,
                    Path(operation.file),
                    operation.line,
                    "resttemplate",
                    CommunicationKind.SYNCHRONOUS_HTTP,
                )
            )
    for finding in scan.findings:
        if not finding.check_id.endswith("extract-webclient-url"):
            continue
        relative = finding.path.relative_to(target)
        source = owner(relative.as_posix(), inventory)
        if source is None or source not in services:
            coverage.append(
                CoverageIssue(
                    CoverageReason.AMBIGUOUS_SERVICE,
                    relative.as_posix(),
                    finding.line,
                    "Call source has no discovered service owner.",
                )
            )
            continue
        if not finding.message.startswith("TARGET="):
            coverage.append(
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    relative.as_posix(),
                    finding.line,
                    "Unrecognized topology extraction fact.",
                )
            )
            continue
        value = finding.message.partition("=")[2].strip().strip("\"'")
        destination = resolver.resolve(source, value)
        calls.append(
            ServiceCall(
                source,
                destination,
                relative,
                finding.line,
                finding.check_id,
                CommunicationKind.REACTIVE_HTTP,
            )
        )
    coverage.extend(java.coverage)
    for issue in java.coverage:
        source = owner(issue.file, inventory)
        if source is not None and issue.detail == "JavaParser could not parse source":
            calls.append(ServiceCall(source, None, Path(issue.file), issue.line, "java-unparsed"))
    messaging = bind_messages(java.messages, resolver.configs)
    coverage.extend(messaging.coverage)
    calls.extend(
        ServiceCall(
            link.source,
            link.destination,
            Path(link.file),
            link.line,
            "kafka-message",
            CommunicationKind.ASYNCHRONOUS_MESSAGE,
        )
        for link in messaging.links
    )
    cache = current_cache(cache)
    if cache is not None and cache.target == target and cache.architecture_enabled:
        if cache.architecture is None:
            cache.architecture = await extract_code2dfd(target, inventory, cache=cache)
        imported = architecture_calls(cache.architecture, inventory, rest)
        preferred = {(c.source, c.file, c.line, c.destination) for c in imported}
        recovered = {(c.source, c.file, c.line) for c in imported if c.destination is not None}
        calls = [
            c
            for c in calls
            if (c.source, c.file, c.line, c.destination) not in preferred
            and not (c.destination is None and (c.source, c.file, c.line) in recovered)
        ]
        calls.extend(imported)
        coverage.extend(architecture_call_coverage(cache.architecture, inventory, rest))
        coverage.extend(cache.architecture.coverage)
    for call in calls:
        if call.destination is None:
            unresolved.append(UnresolvedCall(call.file, call.line))
            coverage.append(
                CoverageIssue(
                    CoverageReason.DYNAMIC_DESTINATION,
                    call.file.as_posix(),
                    call.line,
                    "Destination is external, dynamic, or ambiguous; no local edge was inferred.",
                )
            )
        else:
            graph.add_edge(call.source, call.destination)
    graph.graph["coverage"] = tuple(dict.fromkeys(coverage))
    graph.graph["calls"] = tuple(calls)
    graph.graph["unresolved_calls"] = tuple(unresolved)
    return graph
