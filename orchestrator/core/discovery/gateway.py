"""Bounded Spring Gateway declarations; routing definitions are not application calls."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from orchestrator.core.discovery.deployment import PathRewrite

if TYPE_CHECKING:
    from orchestrator.core.analysis.cache import ExtractionCache
    from orchestrator.core.discovery.deployment import DeploymentContext, GatewayRoute
    from orchestrator.core.discovery.deployment_relationships import DeploymentRelationship
    from orchestrator.core.discovery.services import Service

GATEWAY_PREFIXES = ("spring.cloud.gateway", "spring.cloud.gateway.server.webflux")


@dataclass(frozen=True, slots=True)
class GatewayDefinition:
    source: str
    file: str
    index: int
    uri: str = field(repr=False)
    prefix: str
    match: str
    rewrites: tuple[PathRewrite, ...]
    limits: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class GatewayInventory:
    routes: tuple["GatewayRoute", ...]
    relationships: tuple["DeploymentRelationship", ...]


def gateway_inventory(
    target: Path,
    services: tuple["Service", ...],
    context: "DeploymentContext",
    *,
    cache: "ExtractionCache | None" = None,
) -> GatewayInventory:
    from orchestrator.core.discovery.config import selected_properties
    from orchestrator.core.discovery.deployment import GatewayRoute
    from orchestrator.core.discovery.deployment_relationships import (
        DeploymentRelationship,
        RelationshipKind,
        RelationshipStatus,
    )
    from orchestrator.core.discovery.inventory import _code
    from orchestrator.core.discovery.maven import projects
    from orchestrator.core.discovery.resolution import ServiceResolver
    from orchestrator.core.discovery.services import service_aliases

    artifacts = {
        "spring-cloud-starter-gateway",
        "spring-cloud-starter-gateway-server-webflux",
        "spring-cloud-gateway-server",
        "spring-cloud-gateway-server-webflux",
    }
    enabled = {
        path.parent.relative_to(target).as_posix()
        for path, project in projects(target)
        if any(
            d.group_id == "org.springframework.cloud"
            and d.artifact_id in artifacts
            and d.scope in {"compile", "runtime", "provided"}
            for d in project.dependencies
        )
    }
    for service in context.services:
        for name in ("build.gradle", "build.gradle.kts"):
            path = target / service.root / name
            if path.is_file():
                text = _code(path.read_text(), strings=True)
                if not re.search(
                    r"\b(?:if|when|apply|evaluate|testing|sourceSets)\b", text
                ) and re.search(
                    r"""\b(?:implementation|api|runtimeOnly)\s*\(?\s*["']org\.springframework\.cloud:(spring-cloud-(?:starter-gateway(?:-server-webflux)?|gateway-server(?:-webflux)?))(?:[:"'])""",
                    text,
                ):
                    enabled.add(service.root)
    selected = {s.root: s for s in context.services}
    roots = {s.name: s.root for s in services}
    facts = {
        s.name: selected_properties(context, selected[s.root])
        for s in services
        if s.root in selected
    }
    resolver = ServiceResolver(
        {name: result.mapping() for name, result in facts.items()},
        aliases=service_aliases(target, services, cache=cache),
        cache=cache,
    )
    routes = []
    relationships = []
    for name, result in facts.items():
        root = roots[name]
        config = result.mapping()
        origins = {p.key: p.origins for p in result.properties}
        file = next(
            (
                path
                for key, paths in origins.items()
                if ".routes[" in key
                for path in paths
                if not path.startswith("environment:")
            ),
            next(iter(selected[root].config_files), selected[root].root),
        )
        definitions = configured_routes(root, config, file)
        if not definitions and (
            root in enabled or any(key.startswith("spring.cloud.gateway.") for key in config)
        ):
            relationships.append(
                DeploymentRelationship(
                    RelationshipKind.ROUTING,
                    root,
                    None,
                    file,
                    RelationshipStatus.UNRESOLVED,
                    reason="gateway_namespace_or_routes_unresolved",
                )
            )
        for definition in definitions:
            limits = list(definition.limits)
            if root not in enabled or selected[root].framework != "spring":
                limits.append("gateway_feature_unresolved")
            host = (
                urlsplit(definition.uri).hostname
                if "gateway_destination_unsupported" not in definition.limits
                else None
            )
            owners = resolver.candidates(host, name) if host else frozenset()
            destination = roots[next(iter(owners))] if len(owners) == 1 else None
            if destination not in selected:
                destination = None
                limits.append("gateway_destination_unresolved")
            relationships.append(
                DeploymentRelationship(
                    RelationshipKind.ROUTING,
                    root,
                    destination,
                    definition.file,
                    RelationshipStatus.UNRESOLVED if limits else RelationshipStatus.ESTABLISHED,
                    f"route:{definition.index}",
                    "; ".join(limits) if limits else None,
                )
            )
            if not limits:
                routes.append(
                    GatewayRoute(
                        definition.prefix,
                        destination,
                        rewrites=definition.rewrites,
                        match=definition.match,
                        gateway=root,
                    )
                )
    return GatewayInventory(tuple(dict.fromkeys(routes)), tuple(dict.fromkeys(relationships)))


def _entries(config: Mapping[str, str], prefix: str) -> tuple[tuple[str, str, dict[str, str]], ...]:
    rows: dict[int, dict[str, str]] = {}
    for key, value in config.items():
        matched = re.fullmatch(re.escape(prefix) + r"\[(\d+)\](.*)", key)
        if matched:
            rows.setdefault(int(matched[1]), {})[matched[2]] = value
    if len(rows) > 64 or sorted(rows) != list(range(len(rows))):
        return (("unsupported", "", {}),)
    result: list[tuple[str, str, dict[str, str]]] = []
    for _, row in sorted(rows.items()):
        if "" in row:
            name, _, value = row[""].partition("=")
            result.append((name, value, {}))
        else:
            result.append(
                (
                    row.get(".name", "unsupported"),
                    "",
                    {
                        key.removeprefix(".args."): value
                        for key, value in row.items()
                        if key.startswith(".args.")
                    },
                )
            )
    return tuple(result)


def configured_routes(
    source: str, config: Mapping[str, str], file: str
) -> tuple[GatewayDefinition, ...]:
    roots = [p for p in GATEWAY_PREFIXES if any(key.startswith(p + ".routes[") for key in config)]
    result = []
    for root in roots:
        indices = sorted(
            {
                int(match[1])
                for key in config
                if (match := re.fullmatch(re.escape(root) + r"\.routes\[(\d+)\]\..+", key))
            }
        )
        for index in indices[:64]:
            prefix = f"{root}.routes[{index}]"
            limits = set()
            if len(roots) != 1 or len(indices) > 64 or indices != list(range(len(indices))):
                limits.add("gateway_indices_or_namespace_unsupported")
            if any(key.startswith(root + ".default-filters") for key in config):
                limits.add("gateway_default_filters_unmodeled")
            if config.get(root + ".discovery.locator.enabled", "false").lower() != "false":
                limits.add("gateway_discovery_routes_unmodeled")
            uri = config.get(prefix + ".uri", "")
            try:
                target = urlsplit(uri)
                port = target.port
            except ValueError:
                target = urlsplit("")
                port = None
            if (
                target.scheme not in {"http", "https", "lb"}
                or not target.hostname
                or target.username is not None
                or target.password is not None
                or target.query
                or target.fragment
                or target.path not in {"", "/"}
                or any(c in uri for c in "${}\r\n\0")
                or port is not None
                and not 1 <= port <= 65535
            ):
                limits.add("gateway_destination_unsupported")
            paths = []
            for name, value, args in _entries(config, prefix + ".predicates"):
                if name != "Path":
                    limits.add("gateway_predicate_unsupported")
                    continue
                if args:
                    if set(args) == {"pattern"}:
                        value = args["pattern"]
                    elif set(args) == {"patterns[0]"}:
                        value = args["patterns[0]"]
                    else:
                        limits.add("gateway_predicate_unsupported")
                        continue
                paths.extend(value.split(","))
            if not paths:
                paths = ["/**"]
            rewrites = []
            for name, value, args in _entries(config, prefix + ".filters"):
                expected = {
                    "StripPrefix": "parts",
                    "PrefixPath": "prefix",
                    "SetPath": "template",
                }.get(name)
                if args:
                    if expected is None or set(args) != {expected}:
                        limits.add("gateway_filter_unsupported")
                        continue
                    value = args[expected]
                if (
                    name == "StripPrefix"
                    and re.fullmatch(r"[0-9]+", value)
                    and len(value) <= 2
                    and int(value) <= 32
                ):
                    rewrites.append(PathRewrite("strip_segments", str(int(value))))
                elif (
                    name in {"PrefixPath", "SetPath"}
                    and re.fullmatch(r"/[A-Za-z0-9._~/-]*", value)
                    and "//" not in value
                    and not any(p in {".", ".."} for p in value.split("/"))
                ):
                    if name == "PrefixPath" and value == "/":
                        continue
                    rewrites.append(
                        PathRewrite(
                            "add_prefix" if name == "PrefixPath" else "replace_path",
                            value.rstrip("/") or "/",
                        )
                    )
                else:
                    limits.add("gateway_filter_unsupported")
            for pattern in paths[:16]:
                pattern = pattern.strip()
                wildcard = pattern.endswith("/**")
                path = pattern[:-3] or "/" if wildcard else pattern
                local_limits = set(limits)
                if (
                    len(paths) > 16
                    or not re.fullmatch(r"/[A-Za-z0-9._~/-]*", path)
                    or "//" in path
                    or any(p in {".", ".."} for p in path.split("/"))
                    or path != "/"
                    and path.endswith("/")
                ):
                    local_limits.add("gateway_path_unsupported")
                result.append(
                    GatewayDefinition(
                        source,
                        file,
                        index,
                        uri,
                        path,
                        "prefix" if wildcard else "exact_optional_slash",
                        tuple(rewrites),
                        tuple(sorted(local_limits)),
                    )
                )
    return tuple(result)
