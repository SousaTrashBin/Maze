"""Deployment relationships are contextual facts, never application-call edges."""

import hashlib
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from orchestrator.core.analysis.cache import ExtractionCache
    from orchestrator.core.discovery.deployment import DeploymentContext
    from orchestrator.core.discovery.services import Service


class RelationshipKind(StrEnum):
    ROUTING = "routing"
    CONFIGURATION = "configuration_dependency"
    DISCOVERY = "discovery_dependency"
    STARTUP = "startup_order"
    STORAGE = "storage_binding"


class RelationshipStatus(StrEnum):
    ESTABLISHED = "established"
    UNRESOLVED = "unresolved"


@dataclass(frozen=True, slots=True)
class DeploymentRelationship:
    kind: RelationshipKind
    source: str
    destination: str | None
    file: str
    status: RelationshipStatus
    resource: str | None = None
    reason: str | None = None


def contextual_relationships(
    target: Path,
    services: tuple["Service", ...],
    context: "DeploymentContext",
    *,
    cache: "ExtractionCache | None" = None,
) -> tuple[DeploymentRelationship, ...]:
    from orchestrator.core.discovery.compose import read_compose
    from orchestrator.core.discovery.config import selected_config
    from orchestrator.core.discovery.resolution import ServiceResolver
    from orchestrator.core.discovery.services import service_aliases

    selected = {s.root: s for s in context.services}
    roots = {s.name: s.root for s in services}
    configs = {
        s.name: selected_config(context, selected[s.root]) for s in services if s.root in selected
    }
    resolver = ServiceResolver(
        configs, aliases=service_aliases(target, services, cache=cache), cache=cache
    )
    result = []
    for name, config in configs.items():
        root = roots[name]
        file = next(iter(selected[root].config_files), selected[root].root)
        for key, value in config.items():
            kind = (
                RelationshipKind.CONFIGURATION
                if key in {"spring.cloud.config.uri", "spring.config.import"}
                else RelationshipKind.DISCOVERY
                if key.lower()
                in {"eureka.client.serviceurl.defaultzone", "eureka.client.service-url.defaultzone"}
                else None
            )
            if kind is None:
                continue
            if key == "spring.config.import" and "${" in value:
                result.append(
                    DeploymentRelationship(
                        kind,
                        root,
                        None,
                        file,
                        RelationshipStatus.UNRESOLVED,
                        reason="Configuration import remains unresolved",
                    )
                )
                continue
            for declaration in value.split(","):
                uri = declaration.removeprefix("optional:")
                if key == "spring.config.import" and not uri.startswith("configserver:"):
                    continue
                uri = uri.removeprefix("configserver:")
                try:
                    host = (
                        urlsplit(uri).hostname
                        if "://" in uri and not any(c in uri for c in "${}")
                        else None
                    )
                except ValueError:
                    host = None
                owners = resolver.candidates(host, name) if host else frozenset()
                destination = roots[next(iter(owners))] if len(owners) == 1 else None
                result.append(
                    DeploymentRelationship(
                        kind,
                        root,
                        destination,
                        file,
                        RelationshipStatus.ESTABLISHED
                        if destination is not None
                        else RelationshipStatus.UNRESOLVED,
                        reason=None
                        if destination
                        else "Destination ownership unresolved; no application call inferred",
                    )
                )
    compose = read_compose(target, cache=cache).services
    for service in compose:
        if service.root not in selected:
            continue
        assert service.root is not None
        for dependency in service.startup_dependencies:
            matches = [s for s in compose if s.file == service.file and s.name == dependency]
            destination = (
                matches[0].root if len(matches) == 1 and matches[0].root in selected else None
            )
            result.append(
                DeploymentRelationship(
                    RelationshipKind.STARTUP,
                    service.root,
                    destination,
                    service.file,
                    RelationshipStatus.ESTABLISHED
                    if destination is not None
                    else RelationshipStatus.UNRESOLVED,
                    reason="Declared startup ordering; application communication is not established",
                )
            )
        for volume in service.volumes:
            identity = (
                hashlib.sha256((service.file + "\0" + (volume.source or "")).encode()).hexdigest()[
                    :16
                ]
                if volume.source and service.volume_identity_supported
                else None
            )
            result.append(
                DeploymentRelationship(
                    RelationshipKind.STORAGE,
                    service.root,
                    None,
                    service.file,
                    RelationshipStatus.ESTABLISHED if identity else RelationshipStatus.UNRESOLVED,
                    "mount:" + identity if identity else None,
                    "Declared mount binding; database ownership/communication is not established",
                )
            )
    if context.compose_files == ():
        from orchestrator.core.discovery.deployment_selection import deployment_selections
        from orchestrator.core.discovery.kubernetes import read_kubernetes

        scenarios = tuple(
            s for s in deployment_selections(target) if context.name == "scenario:" + s.id
        )
        for workload in read_kubernetes(target, scenarios=scenarios).workloads if scenarios else ():
            if workload.application not in selected:
                continue
            assert workload.application is not None
            for mount in workload.mounts:
                resource = (
                    (
                        workload.scenario_id
                        + "\0"
                        + workload.namespace
                        + "\0"
                        + mount.kind
                        + "\0"
                        + mount.resource
                    )
                    if mount.resource is not None
                    else workload.id + "\0" + mount.volume
                )
                identity = hashlib.sha256(resource.encode()).hexdigest()[:16]
                status = (
                    RelationshipStatus.UNRESOLVED
                    if mount.limits
                    else RelationshipStatus.ESTABLISHED
                )
                result.append(
                    DeploymentRelationship(
                        RelationshipKind.STORAGE,
                        workload.application,
                        None,
                        workload.file,
                        status,
                        "mount:" + identity,
                    )
                )
                if mount.kind in {"ConfigMap", "Secret"}:
                    result.append(
                        DeploymentRelationship(
                            RelationshipKind.CONFIGURATION,
                            workload.application,
                            None,
                            workload.file,
                            status,
                            "configuration:" + identity,
                        )
                    )
    return tuple(dict.fromkeys(result))
