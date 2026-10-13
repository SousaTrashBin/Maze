"""Explicit, invocation-owned deployment evidence; never consult the host environment."""

import hashlib
import json
import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.coverage import CoverageIssue, CoverageReason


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

    def forward_path(self, path: str) -> tuple[str | None, str | None]:
        if any(c in path for c in "%\\") or any(p in {".", ".."} for p in path.split("/")):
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

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(
            json.dumps(self.metadata(), sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

    def metadata(self) -> dict[str, Any]:
        # Values and route URLs are deliberately excluded from portable artifacts.
        return {
            "name": self.name,
            "manifest": self.manifest,
            "inputs": [{"path": i.path, "sha256": i.sha256} for i in self.inputs],
            "services": [{"root": s.root, "profile": s.profile} for s in self.services],
        }

    def service_for(self, directory: Path) -> ServiceContext | None:
        matches = [s for s in self.services if directory.is_relative_to(self.target / s.root)]
        return max(matches, key=lambda s: len(Path(s.root).parts)) if matches else None

    def verify(self) -> None:
        if load_context(self.target, self.target / self.manifest) != self:
            raise ValueError("Selected deployment context changed; rerun preparation")

    def matching_routes(self, value: str) -> tuple[GatewayRoute, ...]:
        parsed = urlsplit(value)

        def authority(url: str) -> tuple[str, str | None, int]:
            p = urlsplit(url)
            return p.scheme, p.hostname, p.port or (443 if p.scheme == "https" else 80)

        return tuple(
            r
            for r in self.routes
            if authority(value) == authority(r.prefix)
            and (
                parsed.path == urlsplit(r.prefix).path
                or parsed.path.startswith(urlsplit(r.prefix).path.rstrip("/") + "/")
            )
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
        or data["schema_version"] not in {1, 2}
        or set(data) != {"schema_version", "name", "sources", "services", "routes"}
        or not isinstance(data["services"], list)
        or not data["services"]
        or not isinstance(data["sources"], list)
        or not data["sources"]
        or not isinstance(data["routes"], list)
    ):
        raise ValueError("Invalid deployment context schema")
    paths = {manifest, *(_local(root, p) for p in data["sources"])}
    services = []
    for row in data["services"]:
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
        paths.update(files)
        services.append(
            ServiceContext(
                directory.relative_to(root).as_posix(),
                framework,
                profile,
                tuple(p.relative_to(root).as_posix() for p in files),
                tuple(sorted(environment.items())),
            )
        )
    if len({s.root for s in services}) != len(services):
        raise ValueError("Duplicate deployment service root")
    routes = []
    for row in data["routes"]:
        if (
            not isinstance(row, dict)
            or not {"prefix", "destination"}.issubset(row)
            or set(row) - {"prefix", "destination", "contract", "rewrites"}
            or (data["schema_version"] == 1 and set(row) != {"prefix", "destination"})
        ):
            raise ValueError("Invalid deployment route")
        prefix = _text(row["prefix"])
        parsed = urlsplit(prefix)
        if (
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
            if destination not in {s.root for s in services}:
                raise ValueError(
                    "Route destination must be a selected service root or null (external)"
                )
        contract_service = contract_file = None
        contract = row.get("contract")
        if contract is not None:
            if not isinstance(contract, dict) or set(contract) not in ({"service"}, {"file"}):
                raise ValueError("Route contract must select exactly one service root or file")
            if "service" in contract:
                contract_service = _text(contract["service"])
                if contract_service not in {s.root for s in services}:
                    raise ValueError("Route contract must name a selected service root")
                if destination is not None and contract_service != destination:
                    raise ValueError("Internal route contract must belong to its destination")
            else:
                if destination is not None:
                    raise ValueError("A contract file binding requires an external destination")
                file = _local(root, contract["file"])
                if file.suffix.lower() not in {".json", ".yaml", ".yml"}:
                    raise ValueError("External contract must be a local JSON/YAML document")
                paths.add(file)
                contract_file = file.relative_to(root).as_posix()
        rewrites = row.get("rewrites", [])
        if not isinstance(rewrites, list) or len(rewrites) > 10:
            raise ValueError("Route rewrites must be a bounded ordered list")
        selected_rewrites = []
        for rewrite in rewrites:
            if not isinstance(rewrite, dict) or set(rewrite) != {"kind", "value"}:
                raise ValueError("Invalid gateway path rewrite")
            kind, value = _text(rewrite["kind"]), _text(rewrite["value"])
            if (
                not value.startswith("/")
                or value.startswith("//")
                or any(c in value for c in "?#{}%\\")
                or any(p in {".", ".."} for p in value.split("/"))
            ):
                raise ValueError("Rewrite value must be a literal absolute URL path")
            selected_rewrites.append(PathRewrite(kind, value))
        routes.append(
            GatewayRoute(
                prefix, destination, contract_service, contract_file, tuple(selected_rewrites)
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
