"""Energy-only bindings of message sends and gRPC calls to the handlers they trigger.

Shared messaging and gRPC extraction feed topology and logical checks with stricter rules.
The energy profile only needs to know which handler a send or an RPC runs, so it binds the
energy facts (``JavaFacts.energy_messages`` and ``energy_rpc``):

- **Messages.** A SmallRye channel's topic is ``mp.messaging.(outgoing|incoming).<ch>.topic``,
  defaulting to the channel name. Spring Kafka topics may use ``${...}`` properties. A send
  reaches every receiving handler with the same topic, in any service. It is asynchronous work,
  labelled ``async message <topic>``.
- **gRPC.** A client call on service S reaches the Java provider of S with a method of the same
  name. With no Java provider (for example a Kotlin one), the call still counts as a request on
  the one other service whose ``.proto`` declares S, and its handler work is a gap.

Unnamed topics, unmatched receivers and unknown providers keep a destination of ``None`` and a
reason, so the profile records a gap instead of zero work.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace

from orchestrator.core.discovery.resolution import expand
from orchestrator.core.discovery.services import Service, owner
from orchestrator.core.java.models import JavaEnergyMessage, JavaFacts

_PROTO_SERVICE = re.compile(r"^\s*service\s+(\w+)\s*\{", re.M)


@dataclass(frozen=True, slots=True)
class RemoteCall:
    source: str
    file: str
    line: int
    column: int
    label: str
    destination: str | None
    # The handler's file and line in the destination, when it is Java source.
    handler: tuple[str, int] | None
    reason: str = ""


def _topic(message: JavaEnergyMessage, config: Mapping[str, str]) -> str | None:
    if not message.names:
        return None
    name = message.names[0]
    if message.kind == "smallrye":
        direction = "outgoing" if message.role == "send" else "incoming"
        name = config.get(f"mp.messaging.{direction}.{name}.topic", name)
    value = expand(dict(config), name)
    return None if "${" in value else value


def remote_calls(
    services: tuple[Service, ...],
    java: JavaFacts,
    configuration: Mapping[str, Mapping[str, str]],
    source_files: Mapping[str, str],
) -> tuple[RemoteCall, ...]:
    roots = {s.name: s.root for s in services}

    def config(service: str) -> Mapping[str, str]:
        return configuration.get(roots.get(service, ""), {})

    calls: list[RemoteCall] = []
    receivers: dict[str, list[JavaEnergyMessage]] = {}
    for message in java.energy_messages:
        if message.role == "receive":
            for name in message.names:
                topic = _topic(replace(message, names=(name,)), config(message.service))
                if topic:
                    receivers.setdefault(topic, []).append(message)
    for message in java.energy_messages:
        if message.role != "send":
            continue
        site = (message.service, message.file, message.line, message.column)
        topic = _topic(message, config(message.service))
        if topic is None:
            calls.append(
                RemoteCall(*site, "async message ?", None, None, "message topic is unresolved")
            )
            continue
        targets = receivers.get(topic, [])
        if not targets:
            calls.append(
                RemoteCall(
                    *site,
                    f"async message {topic}",
                    None,
                    None,
                    f"no source receiver of topic {topic}",
                )
            )
        calls.extend(
            RemoteCall(*site, f"async message {topic}", t.service, (t.file, t.line))
            for t in targets
        )

    providers = [r for r in java.energy_rpc if r.role == "provider"]
    proto_owners: dict[str, set[str]] = {}
    for path, text in source_files.items():
        if path.endswith(".proto") and (service := owner(path, services)):
            for declared in _PROTO_SERVICE.findall(text):
                proto_owners.setdefault(declared, set()).add(service)
    for call in java.energy_rpc:
        if call.role != "client":
            continue
        site = (call.service, call.file, call.line, call.column)
        label = f"GRPC {call.rpc_service}/{call.method}"
        handlers = [
            (p.service, (p.file, line))
            for p in providers
            if p.rpc_service == call.rpc_service and p.service != call.service
            for name, line in p.methods
            if name == call.method
        ]
        if len(handlers) == 1:
            calls.append(RemoteCall(*site, label, handlers[0][0], handlers[0][1]))
            continue
        others = sorted(proto_owners.get(call.rpc_service, set()) - {call.service})
        if not handlers and len(others) == 1:
            calls.append(
                RemoteCall(
                    *site,
                    label,
                    others[0],
                    None,
                    f"{others[0]}: gRPC handler of {label} is not Java source",
                )
            )
        else:
            calls.append(
                RemoteCall(
                    *site,
                    label,
                    None,
                    None,
                    f"{label} has {len(handlers) or len(others)} candidate providers",
                )
            )
    return tuple(calls)
