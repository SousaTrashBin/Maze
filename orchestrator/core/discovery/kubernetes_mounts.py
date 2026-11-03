"""Project local configuration resources into declared container paths, without I/O."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from typing import Any


@dataclass(frozen=True, slots=True)
class ConfigurationData:
    values: tuple[tuple[str, str | None], ...] | None = field(repr=False)
    file: str | None
    limits: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ConfigurationMount:
    volume: str
    path: str
    kind: str
    resource: str | None
    key: str | None
    source_file: str | None
    content: str | None = field(repr=False)
    limits: tuple[str, ...]
    covered_directory: str | None = None


@dataclass(frozen=True, slots=True)
class ConfigurationMountSummary:
    volume: str
    path: str
    kind: str
    resource: str | None
    key: str | None
    source_file: str | None
    limits: tuple[str, ...]
    covered_directory: str | None = None


def mount_summary(mount: ConfigurationMount) -> ConfigurationMountSummary:
    return ConfigurationMountSummary(
        mount.volume,
        mount.path,
        mount.kind,
        mount.resource,
        mount.key,
        mount.source_file,
        mount.limits,
        mount.covered_directory,
    )


def _rows(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise ValueError("Kubernetes mount declarations require a list of mappings")
    return value


def _relative(value: Any) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and not value.startswith(("..", "/"))
        and not any(p in {"..", "."} for p in value.split("/"))
        and "\\" not in value
        and "\x00" not in value
    )


def configuration_mounts(
    raw_volumes: Any,
    raw_mounts: Any,
    lookup: Callable[[str, str], ConfigurationData],
) -> tuple[ConfigurationMount, ...]:
    volumes = _rows(raw_volumes)
    result = []
    for mount in _rows(raw_mounts):
        name, target = mount.get("name"), mount.get("mountPath")
        if not isinstance(name, str) or not isinstance(target, str):
            raise ValueError("Kubernetes mount identity is invalid")
        limits: set[str] = set()
        kind, resource, source_file = "unknown", None, None
        matches = [v for v in volumes if v.get("name") == name]
        items: list[tuple[str | None, str | None, str | None]] = []
        subpath = mount.get("subPath")
        valid_target = (
            target.startswith("/")
            and ".." not in target.split("/")
            and "\\" not in target
            and "\x00" not in target
        )
        if (
            not valid_target
            or mount.get("subPathExpr") is not None
            or subpath is not None
            and not _relative(subpath)
        ):
            limits.add("configuration_path_unsupported")
        elif len(matches) != 1:
            limits.add(
                "configuration_volume_missing" if not matches else "configuration_volume_ambiguous"
            )
        else:
            volume = matches[0]
            sources = [
                (k, volume[key], label)
                for key, k, label in (
                    ("configMap", "ConfigMap", "name"),
                    ("secret", "Secret", "secretName"),
                )
                if key in volume
            ]
            if len(sources) != 1 or set(volume) - {"name", "configMap", "secret"}:
                limits.add("configuration_volume_unsupported")
            else:
                kind, reference, label = sources[0]
                if not isinstance(reference, dict) or not isinstance(reference.get(label), str):
                    raise ValueError("Kubernetes configuration volume reference is invalid")
                resource = reference[label]
                data = lookup(kind, resource)
                source_file = data.file
                limits.update(data.limits)
                values = dict(data.values or ())
                selected = reference.get("items")
                if selected is None:
                    items = [(key, key, value) for key, value in values.items()]
                else:
                    for item in _rows(selected):
                        key, relative = item.get("key"), item.get("path")
                        if not isinstance(key, str) or not _relative(relative):
                            limits.add("configuration_path_unsupported")
                            continue
                        items.append((key, relative, values.get(key)))
                        if key not in values:
                            limits.add("configuration_key_missing")
                if data.values is None:
                    items = [(key, relative, None) for key, relative, _ in items]
        emitted = False
        for key, relative, content in items:
            if not _relative(relative):
                limits.add("configuration_path_unsupported")
                continue
            assert isinstance(relative, str)
            path = str(PurePosixPath(target) / relative)
            if subpath is not None:
                if relative == subpath:
                    path = target
                elif relative.startswith(subpath + "/"):
                    path = str(PurePosixPath(target) / relative[len(subpath) + 1 :])
                else:
                    continue
            item_limits = set(limits)
            if content is None:
                item_limits.add("configuration_content_unresolved")
            result.append(
                ConfigurationMount(
                    name,
                    path,
                    kind,
                    resource,
                    key,
                    source_file,
                    content,
                    tuple(sorted(item_limits)),
                    target if subpath is None and not item_limits else None,
                )
            )
            emitted = True
        if not emitted:
            if subpath is not None and not limits:
                limits.add("configuration_subpath_unresolved")
            result.append(
                ConfigurationMount(
                    name,
                    target,
                    kind,
                    resource,
                    None,
                    source_file,
                    None,
                    tuple(sorted(limits)),
                    target if source_file is not None and not limits and subpath is None else None,
                )
            )
    return tuple(
        replace(
            m, content=None, limits=tuple(sorted(set(m.limits) | {"configuration_mount_ambiguous"}))
        )
        if any(
            i != j
            and (
                m.path == other.path
                or m.path.startswith(other.path.rstrip("/") + "/")
                or other.path.startswith(m.path.rstrip("/") + "/")
            )
            for j, other in enumerate(result)
        )
        else m
        for i, m in enumerate(result)
    )
