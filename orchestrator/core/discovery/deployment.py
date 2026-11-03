"""Explicit, invocation-owned deployment evidence; never consult the host environment."""

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.deployment_relationships import (
    DeploymentRelationship,
    RelationshipKind,
    RelationshipStatus,
)


class DestinationKind(StrEnum):
    INTERNAL = "internal"
    EXTERNAL = "external"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ContextInput:
    path: str
    sha256: str


@dataclass(frozen=True, slots=True)
class ServiceContext:
    root: str
    framework: str
    profile: str
    config_files: tuple[str, ...]
    environment: tuple[tuple[str, str | None], ...]


@dataclass(frozen=True, slots=True)
class PathRewrite:
    kind: str
    value: str


@dataclass(frozen=True, slots=True)
class GatewayRoute:
    prefix: str
    destination: str | None
    contract_service: str | None = None
    contract_file: str | None = None
    rewrites: tuple[PathRewrite, ...] = ()
    match: str = "prefix"
    gateway: str | None = None

    def forward_path(self, path: str) -> tuple[str | None, str | None]:
        if (
            any(c in path for c in "%\\")
            or "//" in path
            or any(p in {".", ".."} for p in path.split("/"))
        ):
            return None, "Encoded or normalized gateway paths are unsupported."
        for rewrite in self.rewrites:
            if rewrite.kind == "add_prefix":
                path = rewrite.value + path
            elif rewrite.kind == "strip_prefix":
                if not path.startswith(rewrite.value):
                    return None, "Selected strip_prefix does not match the request path."
                path = path[len(rewrite.value) :]
                if path and not path.startswith("/"):
                    path = "/" + path
            elif rewrite.kind == "strip_prefix_ci":
                if not path.lower().startswith(rewrite.value.lower()) or path[len(rewrite.value) :][
                    :1
                ] not in {"", "/"}:
                    return None, "Selected strip prefix does not match the request path."
                path = path[len(rewrite.value) :] or "/"
            elif rewrite.kind == "replace_path":
                path = rewrite.value
            elif rewrite.kind == "strip_segments":
                parts = path.split("/")[1:]
                path = "/" + "/".join(parts[int(rewrite.value) :])
            else:
                return None, "Selected gateway transformation is unsupported."
        if not path:
            return None, "Gateway rewrites produce an empty provider path."
        return path, None


@dataclass(frozen=True, slots=True)
class DeploymentContext:
    target: Path
    name: str
    manifest: str
    inputs: tuple[ContextInput, ...]
    services: tuple[ServiceContext, ...]
    routes: tuple[GatewayRoute, ...]
    compose_files: tuple[str, ...] | None = None
    compose_profiles: tuple[str, ...] | None = None
    aliases: tuple[tuple[str, str], ...] = ()
    relationships: tuple[DeploymentRelationship, ...] = ()

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(
            json.dumps(self.metadata(), sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

    def metadata(self) -> dict[str, Any]:
        # Values and route URLs are deliberately excluded from portable artifacts.
        metadata = {
            "name": self.name,
            "manifest": self.manifest,
            "inputs": [{"path": i.path, "sha256": i.sha256} for i in self.inputs],
            "services": [{"root": s.root, "profile": s.profile} for s in self.services],
        }
        if self.compose_files is not None:
            metadata["compose_files"] = list(self.compose_files)
        if self.compose_profiles is not None:
            metadata["compose_profiles"] = list(self.compose_profiles)
            metadata["aliases"] = [list(a) for a in self.aliases]
        if self.relationships:
            metadata["relationships"] = [asdict(r) for r in self.relationships]
        return metadata

    def service_for(self, directory: Path) -> ServiceContext | None:
        matches = [s for s in self.services if directory.is_relative_to(self.target / s.root)]
        return max(matches, key=lambda s: len(Path(s.root).parts)) if matches else None

    def matching_routes(self, value: str, gateway: str | None = None) -> tuple[GatewayRoute, ...]:
        parsed = urlsplit(value)

        def authority(url: str) -> tuple[str, str | None, int]:
            p = urlsplit(url)
            return p.scheme, p.hostname, p.port or (443 if p.scheme == "https" else 80)

        def path_matches(route: GatewayRoute) -> bool:
            path, prefix = parsed.path or "/", urlsplit(route.prefix).path
            if route.match.startswith("insensitive_"):
                path, prefix = path.lower(), prefix.lower()
            if route.match == "exact":
                return path == prefix
            if route.match == "exact_optional_slash":
                return path in {prefix, prefix + "/" if prefix != "/" else "/"}
            if route.match == "insensitive_startswith":
                return path.startswith(prefix)
            return path == prefix or path.startswith(prefix.rstrip("/") + "/")

        return tuple(
            r
            for r in self.routes
            if (
                r.gateway == gateway
                if r.gateway is not None
                else authority(value) == authority(r.prefix)
            )
            and path_matches(r)
        )


def _text(value: Any) -> str:
    if not isinstance(value, str) or not value or any(c in value for c in "\r\n\0"):
        raise ValueError("Deployment context requires nonempty single-line strings")
    return value


def _local(root: Path, value: Any, *, directory: bool = False) -> Path:
    relative = Path(_text(value))
    path = root / relative
    if relative.is_absolute() or ".." in relative.parts or not path.resolve().is_relative_to(root):
        raise ValueError("Deployment input must be source-relative without traversal")
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("Deployment inputs must not contain symbolic links")
    if not (path.is_dir() if directory else path.is_file()):
        raise ValueError("Deployment input does not exist")
    return path


def _parse_service(root: Path, row: Any) -> ServiceContext:
    if not isinstance(row, dict) or set(row) != {
        "root",
        "framework",
        "profile",
        "config_files",
        "environment",
    }:
        raise ValueError("Invalid deployment service selection")
    directory = _local(root, row["root"], directory=True)
    framework = _text(row["framework"])
    profile = _text(row["profile"])
    if framework not in {"quarkus", "spring"} or not re.fullmatch(r"[\w-]+", profile):
        raise ValueError("Select one literal Spring or Quarkus profile")
    if not isinstance(row["config_files"], list) or not row["config_files"]:
        raise ValueError("Select the service configuration files explicitly")
    files = tuple(_local(root, p) for p in row["config_files"])
    if any(not p.is_relative_to(directory) for p in files):
        raise ValueError("Selected configuration is outside its service")
    if len(set(files)) != len(files):
        raise ValueError("Duplicate selected configuration file")
    environment = row["environment"]
    if not isinstance(environment, dict):
        raise ValueError("Deployment environment must be a mapping")
    for key, value in environment.items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", _text(key)):
            raise ValueError("Invalid environment variable name")
        if value is not None:
            if not isinstance(value, str) or any(c in value for c in "\r\n\0"):
                raise ValueError("Environment values must be single-line strings or null")
    profile_variable = "QUARKUS_PROFILE" if framework == "quarkus" else "SPRING_PROFILES_ACTIVE"
    if environment.get(profile_variable) not in {None, profile}:
        raise ValueError("Environment and selected active profile disagree")
    return ServiceContext(
        directory.relative_to(root).as_posix(),
        framework,
        profile,
        tuple(p.relative_to(root).as_posix() for p in files),
        tuple(sorted(environment.items())),
    )


def _parse_route(
    root: Path, row: Any, service_roots: set[str], schema_version: int
) -> GatewayRoute:
    if (
        not isinstance(row, dict)
        or not {"prefix", "destination"}.issubset(row)
        or set(row)
        - (
            {"prefix", "destination", "contract", "rewrites", "match", "gateway"}
            if schema_version >= 6
            else {"prefix", "destination", "contract", "rewrites", "match"}
            if schema_version >= 5
            else {"prefix", "destination", "contract", "rewrites"}
        )
        or (schema_version == 1 and set(row) != {"prefix", "destination"})
    ):
        raise ValueError("Invalid deployment route")
    prefix = _text(row["prefix"])
    parsed = urlsplit(prefix)
    gateway = row.get("gateway")
    if gateway is not None and (
        not isinstance(gateway, str)
        or gateway not in service_roots
        or not prefix.startswith("/")
        or prefix.startswith("//")
        or any(c in prefix for c in "?#{}%\\")
        or "//" in prefix
        or any(p in {".", ".."} for p in prefix.split("/"))
    ):
        raise ValueError("Gateway route must bind a selected application and literal path")
    if gateway is None and (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or "${" in prefix
    ):
        raise ValueError("Route prefix must be a literal HTTP URL without credentials")
    _ = parsed.port  # Validate malformed ports at the input boundary.
    destination = row["destination"]
    if destination is not None:
        destination = _text(destination)
        if destination not in service_roots:
            raise ValueError("Route destination must be a selected service root or null (external)")
    contract_service = contract_file = None
    contract = row.get("contract")
    if contract is not None:
        if not isinstance(contract, dict) or set(contract) not in ({"service"}, {"file"}):
            raise ValueError("Route contract must select exactly one service root or file")
        if "service" in contract:
            contract_service = _text(contract["service"])
            if contract_service not in service_roots:
                raise ValueError("Route contract must name a selected service root")
            if destination is not None and contract_service != destination:
                raise ValueError("Internal route contract must belong to its destination")
        else:
            if destination is not None:
                raise ValueError("A contract file binding requires an external destination")
            file = _local(root, contract["file"])
            if file.suffix.lower() not in {".json", ".yaml", ".yml"}:
                raise ValueError("External contract must be a local JSON/YAML document")
            contract_file = file.relative_to(root).as_posix()
    rewrites = row.get("rewrites", [])
    if not isinstance(rewrites, list) or len(rewrites) > 10:
        raise ValueError("Route rewrites must be a bounded ordered list")
    selected_rewrites = []
    match = row.get("match", "prefix")
    if match == "exact_optional_slash" and schema_version < 6:
        raise ValueError("Application route matching requires context schema 6")
    if not isinstance(match, str) or match not in {
        "prefix",
        "exact",
        "insensitive_prefix",
        "insensitive_startswith",
        "exact_optional_slash",
    }:
        raise ValueError("Unsupported route path matching")
    for rewrite in rewrites:
        if not isinstance(rewrite, dict) or set(rewrite) != {"kind", "value"}:
            raise ValueError("Invalid gateway path rewrite")
        kind, value = _text(rewrite["kind"]), _text(rewrite["value"])
        if kind == "strip_segments":
            if (
                schema_version < 6
                or not value.isascii()
                or not value.isdecimal()
                or len(value) > 2
                or int(value) > 32
            ):
                raise ValueError("StripPrefix requires a bounded segment count")
            selected_rewrites.append(PathRewrite(kind, value))
            continue
        if (
            not value.startswith("/")
            or value.startswith("//")
            or any(c in value for c in "?#{}%\\")
            or any(p in {".", ".."} for p in value.split("/"))
        ):
            raise ValueError("Rewrite value must be a literal absolute URL path")
        selected_rewrites.append(PathRewrite(kind, value))
    return GatewayRoute(
        prefix,
        destination,
        contract_service,
        contract_file,
        tuple(selected_rewrites),
        match,
        gateway,
    )


def load_context(root: Path, manifest: Path) -> DeploymentContext:
    root = root.resolve()
    if not manifest.is_absolute():
        manifest = manifest.absolute()
    # Normalize platform/root aliases, but never allow an in-source symlink input.
    if manifest.is_symlink() or any(
        p.is_symlink() and p.resolve().is_relative_to(root) and p.resolve() != root
        for p in manifest.parents
    ):
        raise ValueError("Deployment manifest must not contain source symbolic links")
    manifest = manifest.resolve()
    if not manifest.is_relative_to(root):
        raise ValueError("Deployment manifest must be inside the source checkout")
    manifest = _local(root, manifest.relative_to(root).as_posix())
    data = json.loads(manifest.read_text())
    if (
        not isinstance(data, dict)
        or type(data.get("schema_version")) is not int
        or data["schema_version"] not in {1, 2, 3, 4, 5, 6}
        or set(data)
        != (
            {"schema_version", "name", "sources", "services", "routes", "compose_files"}
            if data["schema_version"] == 3
            else {
                "schema_version",
                "name",
                "sources",
                "services",
                "routes",
                "compose_files",
                "compose_profiles",
                "aliases",
            }
            | ({"relationships"} if data["schema_version"] == 6 else set())
            if data["schema_version"] in {4, 5, 6}
            else {"schema_version", "name", "sources", "services", "routes"}
        )
        or not isinstance(data["services"], list)
        or not data["services"]
        or not isinstance(data["sources"], list)
        or not data["sources"]
        or not isinstance(data["routes"], list)
    ):
        raise ValueError("Invalid deployment context schema")
    paths = {manifest, *(_local(root, p) for p in data["sources"])}
    compose_files = None
    if data["schema_version"] in {3, 4, 5} and data["compose_files"] is None:
        raise ValueError("Invalid selected Compose files")
    if data["schema_version"] in {3, 4, 5, 6} and data["compose_files"] is not None:
        if not isinstance(data["compose_files"], list) or not all(
            isinstance(p, str) for p in data["compose_files"]
        ):
            raise ValueError("Invalid selected Compose files")
        selected_compose = tuple(_local(root, p) for p in data["compose_files"])
        if len(set(selected_compose)) != len(selected_compose) or any(
            p.suffix not in {".yaml", ".yml"} for p in selected_compose
        ):
            raise ValueError("Invalid selected Compose files")
        paths.update(selected_compose)
        compose_files = tuple(p.relative_to(root).as_posix() for p in selected_compose)
    profiles = None
    aliases: tuple[tuple[str, str], ...] = ()
    if data["schema_version"] in {4, 5, 6}:
        if data["schema_version"] != 6 or data["compose_profiles"] is not None:
            if not isinstance(data["compose_profiles"], list) or not all(
                isinstance(p, str) and re.fullmatch(r"[\w.-]+", p) for p in data["compose_profiles"]
            ):
                raise ValueError("Invalid selected Compose profiles")
            profiles = tuple(data["compose_profiles"])
        if not isinstance(data["aliases"], list) or not all(
            isinstance(a, list) and len(a) == 2 and all(isinstance(x, str) for x in a)
            for a in data["aliases"]
        ):
            raise ValueError("Invalid selected service aliases")
        aliases = tuple((a[0], a[1]) for a in data["aliases"])
    services = []
    for row in data["services"]:
        service = _parse_service(root, row)
        paths.update(root / path for path in service.config_files)
        from orchestrator.core.discovery.config import selected_sources

        selected, _ = selected_sources(root, service)
        paths.update(root / source.path for source in selected)
        services.append(service)
    if len({s.root for s in services}) != len(services):
        raise ValueError("Duplicate deployment service root")
    routes = []
    service_roots = {service.root for service in services}
    if any(root not in service_roots for _, root in aliases):
        raise ValueError("Selected alias names an unselected application")
    for row in data["routes"]:
        route = _parse_route(root, row, service_roots, data["schema_version"])
        if route.contract_file is not None:
            paths.add(root / route.contract_file)
        routes.append(route)
    relationships = []
    if (
        not isinstance(data.get("relationships", []), list)
        or len(data.get("relationships", [])) > 4096
    ):
        raise ValueError("Invalid deployment relationship inventory")
    for row in data.get("relationships", []):
        if (
            not isinstance(row, dict)
            or set(row) != {"kind", "source", "destination", "file", "status", "resource", "reason"}
            or not isinstance(row["source"], str)
            or row["source"] not in service_roots
            or row["destination"] is not None
            and (not isinstance(row["destination"], str) or row["destination"] not in service_roots)
            or any(
                row[key] is not None and not isinstance(row[key], str)
                for key in ("resource", "reason")
            )
        ):
            raise ValueError("Invalid deployment relationship")
        file = _local(root, row["file"])
        paths.add(file)
        relationships.append(
            DeploymentRelationship(
                RelationshipKind(row["kind"]),
                row["source"],
                row["destination"],
                row["file"],
                RelationshipStatus(row["status"]),
                row["resource"],
                row["reason"],
            )
        )
    return DeploymentContext(
        root,
        _text(data["name"]),
        manifest.relative_to(root).as_posix(),
        tuple(
            ContextInput(p.relative_to(root).as_posix(), hashlib.sha256(p.read_bytes()).hexdigest())
            for p in sorted(paths)
        ),
        tuple(services),
        tuple(routes),
        compose_files,
        profiles,
        aliases,
        tuple(relationships),
    )


def current_context(
    directory: Path, *, cache: ExtractionCache | None = None
) -> DeploymentContext | None:
    from orchestrator.core.analysis.cache import current_cache

    cache = current_cache(cache)
    if cache is not None and directory.resolve().is_relative_to(cache.target):
        return cache.deployment_context
    return None


def context_coverage(context: DeploymentContext) -> tuple[CoverageIssue, ...]:
    return (
        CoverageIssue(
            CoverageReason.UNSUPPORTED,
            context.manifest,
            1,
            f"Deployment context {context.name} is explicitly selected and fingerprinted. "
            "Reviewed environment and routes are static inputs; deployed runtime configuration, "
            "remote imports and framework-wide configuration semantics are not established.",
        ),
    )
