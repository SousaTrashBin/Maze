"""Declared Service-to-container port associations, not observed listeners or calls."""

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeGuard

if TYPE_CHECKING:
    from orchestrator.core.discovery.kubernetes import KubernetesWorkload


@dataclass(frozen=True, slots=True)
class ContainerPort:
    name: str | None
    port: int
    protocol: str


@dataclass(frozen=True, slots=True)
class PortTarget:
    workload_id: str
    port: int
    application: str | None


@dataclass(frozen=True, slots=True)
class ServicePortBinding:
    port: int | None
    target_port: int | str | None
    protocol: str | None
    targets: tuple[PortTarget, ...]
    applications: tuple[str, ...]
    limits: tuple[str, ...]
    name: str | None = None


def _number(value: Any) -> TypeGuard[int]:
    return type(value) is int and 1 <= value <= 65535


def _port_name(value: Any) -> TypeGuard[str]:
    return (
        isinstance(value, str)
        and len(value) <= 15
        and bool(re.fullmatch(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", value))
        and any(c.isalpha() for c in value)
    )


def _rows(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(row, dict) for row in raw):
        raise ValueError("Kubernetes ports require a list of mappings")
    return raw


def container_ports(raw: Any) -> tuple[tuple[ContainerPort, ...], tuple[str, ...]]:
    ports = []
    limits = set()
    for row in _rows(raw):
        name, port, protocol = row.get("name"), row.get("containerPort"), row.get("protocol", "TCP")
        if (
            not _number(port)
            or not isinstance(protocol, str)
            or protocol not in {"TCP", "UDP", "SCTP"}
            or name is not None
            and not _port_name(name)
        ):
            limits.add("container_ports_unsupported")
            continue
        ports.append(ContainerPort(name, port, protocol))
    return tuple(ports), tuple(sorted(limits))


def service_ports(
    raw: Any, workloads: tuple["KubernetesWorkload", ...], *, unavailable: bool = False
) -> tuple[ServicePortBinding, ...]:
    result = []
    pods: dict[str, list[KubernetesWorkload]] = defaultdict(list)
    for workload in workloads:
        pods[workload.id.rsplit("/", 1)[0]].append(workload)
    for row in _rows(raw):
        port = row.get("port")
        destination = row.get("targetPort", port)
        protocol = row.get("protocol", "TCP")
        limits = set()
        targets: list[PortTarget] = []
        valid = (
            _number(port)
            and (_number(destination) or _port_name(destination))
            and isinstance(protocol, str)
            and protocol in {"TCP", "UDP", "SCTP"}
        )
        if not valid:
            limits.add("service_ports_unsupported")
        elif unavailable:
            limits.add("port_routing_unresolved")
        else:
            if not pods:
                limits.add("target_port_unresolved")
            for containers in pods.values():
                matches = {
                    (w.id, p.port): PortTarget(w.id, p.port, w.application)
                    for w in containers
                    for p in w.ports
                    if p.protocol == protocol
                    and (
                        p.port == destination if type(destination) is int else p.name == destination
                    )
                }
                if len(matches) != 1:
                    limits.add("target_port_ambiguous" if matches else "target_port_unresolved")
                    continue
                targets.extend(matches.values())
            if any(target.application is None for target in targets):
                limits.add("application_ownership_unresolved")
        applications = tuple(
            sorted({target.application for target in targets if target.application is not None})
        )
        if len(applications) > 1:
            limits.add("multiple_application_targets")
        result.append(
            ServicePortBinding(
                port if _number(port) else None,
                destination if _number(destination) or _port_name(destination) else None,
                protocol
                if isinstance(protocol, str) and protocol in {"TCP", "UDP", "SCTP"}
                else None,
                tuple(targets),
                applications,
                tuple(sorted(limits)),
                row.get("name") if isinstance(row.get("name"), str) else None,
            )
        )
    return tuple(result)
