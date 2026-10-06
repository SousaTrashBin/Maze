"""Read local Compose declarations without interpolation or Docker execution.

Literal environment values are transient inputs and may contain credentials;
consumers must normalize them before persisting any derived facts.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

COMPOSE_NAMES = frozenset(
    {"compose.yml", "compose.yaml", "docker-compose.yml", "docker-compose.yaml"}
)
IGNORED = frozenset(
    {
        ".git",
        ".github",
        ".venv",
        "node_modules",
        "target",
        "build",
        "test",
        "tests",
        "helm",
        "charts",
        "templates",
        "__pycache__",
    }
)


@dataclass(frozen=True, slots=True)
class ComposeVolume:
    source: str | None
    target: str
    type: str


@dataclass(frozen=True, slots=True)
class ComposeService:
    name: str
    root: str | None
    environment: tuple[tuple[str, str], ...]
    volumes: tuple[ComposeVolume, ...]
    file: str
    volume_identity_supported: bool = True


@dataclass(frozen=True, slots=True)
class ComposeApplication:
    services: tuple[ComposeService, ...]


def _literal(value: object) -> bool:
    return isinstance(value, (str, int, float, bool)) and "$" not in str(value)


def _environment(value: Any) -> tuple[tuple[str, str], ...]:
    if value is None:
        return ()
    if isinstance(value, dict):
        return tuple(
            sorted((str(k), str(v)) for k, v in value.items() if _literal(k) and _literal(v))
        )
    if isinstance(value, list):
        pairs = []
        for entry in value:
            if not isinstance(entry, str):
                raise ValueError("Invalid Compose environment entry")
            key, separator, content = entry.partition("=")
            if separator and key and _literal(content):
                pairs.append((key, content))
        return tuple(pairs)
    raise ValueError("Invalid Compose environment declaration")


def _volumes(value: Any) -> tuple[ComposeVolume, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ValueError("Invalid Compose volumes declaration")
    volumes = []
    for entry in value:
        if isinstance(entry, str):
            if "$" in entry:
                continue
            parts = entry.split(":")
            if len(parts) == 1:
                volumes.append(ComposeVolume(None, parts[0], "volume"))
            elif len(parts) in {2, 3}:
                source, target = parts[:2]
                volumes.append(
                    ComposeVolume(
                        source, target, "bind" if source.startswith((".", "/", "~")) else "volume"
                    )
                )
            else:
                raise ValueError("Unsupported Compose volume path")
        elif isinstance(entry, dict):
            mount_target, mount_source, mount_kind = (
                entry.get("target"),
                entry.get("source"),
                entry.get("type", "volume"),
            )
            if not isinstance(mount_target, str) or not mount_target:
                raise ValueError("Invalid Compose volume mount_target")
            if mount_source is not None and not isinstance(mount_source, str):
                raise ValueError("Invalid Compose volume mount_source")
            if not isinstance(mount_kind, str):
                raise ValueError("Invalid Compose volume type")
            if "$" not in mount_target and (mount_source is None or "$" not in mount_source):
                volumes.append(ComposeVolume(mount_source, mount_target, mount_kind))
        else:
            raise ValueError("Invalid Compose volume entry")
    return tuple(volumes)


def _build_root(build: Any, directory: Path, root: Path) -> str | None:
    if build is None:
        return None
    context = build.get("context", ".") if isinstance(build, dict) else build
    if not isinstance(context, str):
        raise ValueError("Invalid Compose build context")
    if "$" in context or "://" in context or context.startswith(("git@", "service:")):
        return None
    candidate = (directory / context).resolve()
    if not candidate.is_relative_to(root) or not candidate.is_dir():
        return None
    return candidate.relative_to(root).as_posix()


def read_compose(target: Path) -> ComposeApplication:
    """Discover default Compose files and safe local build contexts only."""
    target = target.resolve()
    services = []
    for path in sorted(target.rglob("*")):
        relative = path.relative_to(target)
        if path.name not in COMPOSE_NAMES or any(
            p in IGNORED or p.startswith(".") for p in relative.parts[:-1]
        ):
            continue
        if not path.resolve().is_relative_to(target):
            raise ValueError("Compose file escapes source directory")
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise ValueError(f"Malformed Compose configuration: {relative}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("services"), dict):
            raise ValueError(f"Invalid Compose services declaration: {relative}")
        for name, declaration in data["services"].items():
            if not isinstance(name, str) or not name or not isinstance(declaration, dict):
                raise ValueError(f"Invalid Compose service: {relative}")
            services.append(
                ComposeService(
                    name,
                    _build_root(declaration.get("build"), path.parent, target),
                    _environment(declaration.get("environment")),
                    _volumes(declaration.get("volumes")),
                    relative.as_posix(),
                    volume_identity_supported=not data.get("name")
                    and not any(
                        isinstance(v, dict) and (v.get("name") or v.get("external"))
                        for v in (data.get("volumes") or {}).values()
                    ),
                )
            )
    return ComposeApplication(tuple(services))
