"""Static service-call extraction shared by all analysis pillars.

Only service identities and source locations leave this boundary. Configuration
values and raw URL literals are deliberately excluded from extracted facts.
"""

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import networkx as nx

from orchestrator.core.base_validator import TargetPath
from orchestrator.core.compose import read_compose
from orchestrator.core.config import read_config
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.java_facts import JavaFacts, JavaResponseKind, extract_java
from orchestrator.core.messaging import bind_messages
from orchestrator.core.resolution import PROPERTY_PLACEHOLDER as PROPERTY_PLACEHOLDER
from orchestrator.core.resolution import ServiceResolver as ServiceResolver
from orchestrator.core.rest import RestExtraction, extract_rest, with_java_facts
from orchestrator.core.scanner import run_semgrep
from orchestrator.core.services import Service, discover_services, owner, service_aliases
from orchestrator.core.source import rule_path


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


async def extract_topology(
    target_dir: TargetPath,
    inventory: tuple[Service, ...] | None = None,
    rest: RestExtraction | None = None,
    java: JavaFacts | None = None,
) -> nx.DiGraph:
    """Extract one topology with provenance without executing target code."""
    target = Path(target_dir).resolve()
    if inventory is None:
        inventory = discover_services(target)
    services = {service.name: target / service.root for service in inventory}
    resolver = ServiceResolver(
        {name: read_config(path) for name, path in services.items()},
        aliases=service_aliases(target, inventory),
        blocked_aliases=frozenset(s.name for s in read_compose(target).services if s.root is None),
    )
    graph: nx.DiGraph = nx.DiGraph()
    graph.add_nodes_from(services)
    scan = await run_semgrep(target, rule_path("graph-rules.yml"))
    calls: list[ServiceCall] = []
    unresolved: list[UnresolvedCall] = []
    coverage: list[CoverageIssue] = []
    java = await extract_java(target, inventory) if java is None else java
    rest = with_java_facts(extract_rest(target, inventory, java) if rest is None else rest, java)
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
    java = await extract_java(target, inventory) if java is None else java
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
