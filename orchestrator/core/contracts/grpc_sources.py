"""Bind explicit Java Quarkus roles/calls to captured descriptors and selected settings."""

import json
import re
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.contracts.buf import (
    BufFacts,
    ProtoImage,
    RpcRequiredMethod,
    RpcSourceBinding,
    _rpc_methods,
)
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.compose import read_compose
from orchestrator.core.discovery.property_resolution import configuration_barrier, property_value
from orchestrator.core.discovery.resolution import ServiceResolver, expand, service_alias_key
from orchestrator.core.discovery.services import Service, owner, service_aliases
from orchestrator.core.java.models import JavaFacts, JavaGrpcBinding, JavaGrpcRole


def _java_services(image: ProtoImage, role: JavaGrpcRole) -> dict[str, set[str]]:
    _rpc_methods(image)
    result: dict[str, set[str]] = {}
    for file in json.loads(image.document)["file"]:
        package = file.get("options", {}).get("javaPackage", file.get("package", ""))
        if not isinstance(package, str) or not re.fullmatch(
            r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", package
        ):
            continue
        for service in file.get("service", []):
            name = service["name"]
            if not re.fullmatch(r"[A-Z][A-Za-z0-9]*", name):
                continue
            identity = ".".join(filter(None, (file.get("package", ""), name)))
            types = [name]
            if role is JavaGrpcRole.PROVIDER:
                types.extend((f"{name}Grpc.{name}ImplBase", f"Mutiny{name}Grpc.{name}ImplBase"))
            else:
                types.extend(
                    (
                        f"{name}Grpc.{name}BlockingStub",
                        f"Mutiny{name}Grpc.Mutiny{name}Stub",
                    )
                )
            for spelling in types:
                result.setdefault(f"{package}.{spelling}", set()).add(identity)
    return result


def bind_grpc_sources(
    target: Path,
    services: tuple[Service, ...],
    facts: BufFacts,
    java: JavaFacts,
    configuration: dict[str, dict[str, str]],
    source_files: Mapping[str, str],
    *,
    cache: ExtractionCache,
) -> BufFacts:
    """Freeze bounded bindings during ingestion; validators consume these facts only."""
    if not facts.images or not java.grpc_bindings:
        return facts
    images = {image.service: image for image in facts.images}
    configs = {service.name: configuration[service.root] for service in services}
    resolver = ServiceResolver(
        configs,
        aliases=service_aliases(target, services, cache=cache),
        blocked_aliases=frozenset(
            s.name for s in read_compose(target, cache=cache).services if s.root is None
        ),
        cache=cache,
    )
    coverage = list(facts.coverage)
    providers: dict[tuple[str, str], list[JavaGrpcBinding]] = {}
    clients: list[tuple[str, str, JavaGrpcBinding]] = []
    blocked: set[tuple[str, str | None]] = set()
    unsupported = {
        name
        for file in source_files
        if Path(file).suffix in {".kt", ".kts", ".scala"}
        if (name := owner(file, services)) is not None
    }
    unsupported.update(
        name
        for issue in java.coverage
        if "could not parse source" in issue.detail
        if (name := owner(issue.file, services)) is not None
    )

    def gap(binding: JavaGrpcBinding, detail: str) -> None:
        coverage.append(
            CoverageIssue(CoverageReason.UNSUPPORTED, binding.file, binding.line, detail)
        )

    java_types: dict[tuple[str, JavaGrpcRole], dict[str, set[str]]] = {}
    for binding in java.grpc_bindings:
        source = owner(binding.file, services)
        if source is None:
            continue
        image = images.get(source)
        key = source, binding.role
        if image is not None and key not in java_types:
            java_types[key] = _java_services(image, binding.role)
        identities = java_types.get(key, {}).get(binding.service_type or "", set())
        identity = next(iter(identities)) if len(identities) == 1 else None
        config = configs[source]
        if (
            identity is None
            or (binding.role is JavaGrpcRole.CLIENT and binding.client_name is None)
            or binding.limits
            or source in unsupported
            or configuration_barrier(config)
            or "maze.unknown-configuration-source" in config
            or any(
                key.startswith(("quarkus.arc.exclude-", "quarkus.arc.selected-alternatives"))
                for key in config
            )
        ):
            blocked.add((source, identity))
            gap(
                binding,
                "gRPC source role/generated type or effective bean ownership is unresolved. "
                + " ".join(binding.limits),
            )
            continue
        if binding.role is JavaGrpcRole.PROVIDER:
            providers.setdefault((source, identity), []).append(binding)
        else:
            clients.append((source, identity, binding))
    bindings = []
    unresolved_clients: set[tuple[str, str]] = set()
    for source, identity, client in clients:
        config = configs[source]
        prefix = f"quarkus.grpc.clients.{client.client_name}."
        host = expand(config, property_value(config, prefix + "host", "${MAZE_UNRESOLVED}"))
        port = expand(config, property_value(config, prefix + "port", "9000"))
        destination = (
            resolver.resolve(source, host)
            if host.lower() != "localhost" and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", host)
            else None
        )
        selected = providers.get((destination or "", identity), [])
        provider_config = configs.get(destination or "", {})
        server_port = property_value(
            provider_config,
            "quarkus.http.port"
            if provider_config.get("quarkus.grpc.server.use-separate-server") == "false"
            else "quarkus.grpc.server.port",
            "8080"
            if provider_config.get("quarkus.grpc.server.use-separate-server") == "false"
            else "9000",
        )
        if (
            destination is None
            or destination == source
            or len(selected) != 1
            or destination not in resolver.aliases.get(service_alias_key(host), ())
            or provider_config.get("quarkus.grpc.server.use-separate-server", "true")
            not in {"true", "false"}
            or any(
                key.startswith(("quarkus.grpc.server.xds.", "quarkus.grpc.server.in-process."))
                for key in provider_config
            )
            or port != expand(provider_config, server_port)
            or len(port) > 5
            or not port.isascii()
            or not port.isdigit()
            or not 1 <= int(port) <= 65535
            or property_value(config, prefix + "name-resolver", "dns") != "dns"
            or (source, identity) in blocked
            or (source, None) in blocked
            or (destination, identity) in blocked
            or (destination, None) in blocked
            or destination in unsupported
        ):
            unresolved_clients.add((source, identity))
            gap(
                client,
                "gRPC client destination, selected configuration or unique Java provider declaration is unresolved.",
            )
            continue
        methods: dict[str, list[str]] = {}
        for method in _rpc_methods(images[source], identity):
            if re.fullmatch(r"[A-Z][A-Za-z0-9]*", method.name):
                methods.setdefault(method.name[0].lower() + method.name[1:], []).append(method.name)
        required = []
        for call in client.calls:
            matches = methods.get(call.name, [])
            if len(matches) != 1:
                unresolved_clients.add((source, identity))
                gap(
                    client,
                    "A direct gRPC client call has no unique supported generated RPC method mapping.",
                )
                break
            required.append(RpcRequiredMethod(matches[0], call.file, call.line, call.column))
        if not required:
            unresolved_clients.add((source, identity))
            gap(client, "No direct gRPC client-required RPC call is qualified.")
        if (source, identity) not in unresolved_clients:
            provider = selected[0]
            bindings.append(
                RpcSourceBinding(
                    source, destination, identity, tuple(required), provider.file, provider.line
                )
            )
    return replace(
        facts,
        source_bindings=tuple(
            binding
            for binding in bindings
            if (binding.consumer, binding.rpc_service) not in unresolved_clients
            and (binding.provider, binding.rpc_service) not in unresolved_clients
        ),
        coverage=tuple(coverage),
    )
