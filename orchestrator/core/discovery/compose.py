"""Read local Compose declarations without interpolation or Docker execution.

Literal environment values are transient inputs and may contain credentials;
consumers must normalize them before persisting any derived facts.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from yaml.nodes import MappingNode, Node, SequenceNode

from orchestrator.core.presentation import SourceExcerpt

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
    declaration: SourceExcerpt | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class ComposeService:
    name: str
    root: str | None
    environment: tuple[tuple[str, str], ...]
    volumes: tuple[ComposeVolume, ...]
    file: str
    volume_identity_supported: bool = True
    environment_sources: tuple[tuple[str, str, SourceExcerpt], ...] = ()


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


def _volumes(value: Any, sources: tuple[SourceExcerpt, ...] = ()) -> tuple[ComposeVolume, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ValueError("Invalid Compose volumes declaration")
    volumes = []
    for index, entry in enumerate(value):
        declaration = sources[index] if index < len(sources) else None
        if isinstance(entry, str):
            if "$" in entry:
                continue
            parts = entry.split(":")
            if len(parts) == 1:
                volumes.append(ComposeVolume(None, parts[0], "volume", declaration))
            elif len(parts) in {2, 3}:
                source, target = parts[:2]
                volumes.append(
                    ComposeVolume(
                        source,
                        target,
                        "bind" if source.startswith((".", "/", "~")) else "volume",
                        declaration,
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
                volumes.append(ComposeVolume(mount_source, mount_target, mount_kind, declaration))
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


def _node_value(node: Node | None, key: str) -> Node | None:
    if isinstance(node, MappingNode):
        return next((v for k, v in reversed(node.value) if k.value == key), None)
    return None


def _excerpt(text: str, file: str, start: Node, end: Node | None = None) -> SourceExcerpt:
    """Capture the selected YAML span; exclude unrelated values on flow-style lines."""
    finish = (end or start).end_mark
    begin = start.start_mark
    prefix = text.splitlines()[begin.line][: begin.column]
    # Preserve a standalone list marker; flow-style prefixes may contain unrelated
    # values, so only the selected declaration and its original indentation survive.
    prefix = prefix if prefix.strip() in {"", "-"} else " " * begin.column
    content = prefix + text[begin.index : finish.index]
    return SourceExcerpt(file, begin.line + 1, content)


def _declaration_sources(
    text: str, file: str, node: Node | None
) -> tuple[tuple[tuple[str, str, SourceExcerpt], ...], tuple[SourceExcerpt, ...]]:
    environment = _node_value(node, "environment")
    entries: list[tuple[str, str, SourceExcerpt]] = []
    if isinstance(environment, MappingNode):
        entries = [
            (
                str(k.value),
                str(v.value),
                _excerpt(text, file, v)
                if v.start_mark.index < k.start_mark.index
                else _excerpt(text, file, k, v),
            )
            for k, v in environment.value
        ]
    elif isinstance(environment, SequenceNode):
        entries = [
            (
                str(v.value).partition("=")[0],
                str(v.value).partition("=")[2],
                _excerpt(text, file, v),
            )
            for v in environment.value
        ]
    volumes = _node_value(node, "volumes")
    mounts = (
        tuple(_excerpt(text, file, v) for v in volumes.value)
        if isinstance(volumes, SequenceNode)
        else ()
    )
    return tuple(entries), mounts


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
            text = path.read_text(encoding="utf-8")
            data = yaml.safe_load(text)
            nodes = yaml.compose(text, Loader=yaml.SafeLoader)
        except yaml.YAMLError as exc:
            raise ValueError(f"Malformed Compose configuration: {relative}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"Invalid Compose services declaration: {relative}")
        legacy = "services" not in data and not {
            "version",
            "name",
            "networks",
            "volumes",
            "configs",
            "secrets",
            "include",
        }.intersection(data)
        declarations = data if legacy else data.get("services")
        if (
            not isinstance(declarations, dict)
            or legacy
            and (
                not declarations
                or any(
                    not isinstance(v, dict) or not {"image", "build"}.intersection(v)
                    for v in declarations.values()
                )
            )
        ):
            raise ValueError(f"Invalid Compose services declaration: {relative}")
        service_nodes = nodes if legacy else _node_value(nodes, "services")
        for name, declaration in declarations.items():
            if not isinstance(name, str) or not name or not isinstance(declaration, dict):
                raise ValueError(f"Invalid Compose service: {relative}")
            environment_sources, volume_sources = _declaration_sources(
                text, relative.as_posix(), _node_value(service_nodes, name)
            )
            services.append(
                ComposeService(
                    name,
                    _build_root(declaration.get("build"), path.parent, target),
                    _environment(declaration.get("environment")),
                    _volumes(declaration.get("volumes"), volume_sources),
                    relative.as_posix(),
                    environment_sources=environment_sources,
                    volume_identity_supported=not data.get("name")
                    and not any(
                        isinstance(v, dict) and (v.get("name") or v.get("external"))
                        for v in (data.get("volumes") or {}).values()
                    ),
                )
            )
    return ComposeApplication(tuple(services))
