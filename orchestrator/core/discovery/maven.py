"""Typed local POM inheritance reader; never invokes Maven or fetches parents."""

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

import xmltodict

from orchestrator.core.analysis.base_validator import TargetPath
from orchestrator.core.analysis.cache import ExtractionCache


@dataclass(frozen=True, slots=True)
class MavenDependency:
    group_id: str
    artifact_id: str
    scope: str = "compile"
    version: str = ""

    @property
    def coordinates(self) -> tuple[str, str]:
        return self.group_id, self.artifact_id


@dataclass(frozen=True, slots=True)
class MavenPlugin:
    artifact_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class MavenProject:
    group_id: str
    artifact_id: str
    properties: Mapping[str, str]
    dependencies: tuple[MavenDependency, ...]
    plugins: tuple[MavenPlugin, ...]
    packaging: str = "jar"
    managed_dependencies: tuple[MavenDependency, ...] = ()
    modules: tuple[str, ...] = ()  # <modules> entries, profiles included

    @property
    def coordinates(self) -> tuple[str, str]:
        return self.group_id, self.artifact_id


def _items(value: Any) -> list[dict[str, Any]]:
    """Normalize xmltodict's singleton-or-list representation at the XML boundary."""
    return value if isinstance(value, list) else [value] if isinstance(value, dict) else []


def _read_pom(path: Path, documents: dict[Path, dict[str, Any]] | None = None) -> dict[str, Any]:
    if documents is not None and path in documents:
        return documents[path]
    project = xmltodict.parse(path.read_bytes()).get("project")
    if not isinstance(project, dict):
        raise ValueError(f"Invalid POM: {path}")
    if documents is not None:
        documents[path] = project
    return project


def _expand(value: str | None, properties: Mapping[str, str]) -> str:
    value = value or ""
    for _ in range(10):
        expanded = re.sub(r"\$\{([^}]+)\}", lambda match: properties.get(match[1], match[0]), value)
        if expanded == value:
            break
        value = expanded
    return value


def load_project(
    path: TargetPath,
    seen: frozenset[Path] = frozenset(),
    root: Path | None = None,
    *,
    documents: dict[Path, dict[str, Any]] | None = None,
) -> MavenProject:
    path = Path(path).resolve()
    if path in seen:
        raise ValueError(f"Circular parent POM chain: {path}")
    documents = {} if documents is None else documents
    project = _read_pom(path, documents)
    parent = project.get("parent") or {}
    inherited: MavenProject | None = None
    relative = parent.get("relativePath", "../pom.xml")
    if relative:
        parent_path = (path.parent / relative).resolve()
        if parent_path.is_dir():
            parent_path /= "pom.xml"
        if parent_path.is_file() and (root is None or parent_path.is_relative_to(root)):
            candidate = _read_pom(parent_path, documents)
            candidate_group = candidate.get("groupId") or (candidate.get("parent") or {}).get(
                "groupId"
            )
            if candidate.get("artifactId") == parent.get(
                "artifactId"
            ) and candidate_group == parent.get("groupId"):
                inherited = load_project(parent_path, seen | {path}, root, documents=documents)
    properties = {
        **(inherited.properties if inherited else {}),
        **(project.get("properties") or {}),
    }
    if (parent.get("groupId"), parent.get("artifactId")) == (
        "org.springframework.boot",
        "spring-boot-starter-parent",
    ):
        properties.setdefault("spring-boot.version", _expand(parent.get("version"), properties))
    group = (
        project.get("groupId") or parent.get("groupId") or (inherited.group_id if inherited else "")
    )
    version = project.get("version") or parent.get("version") or ""
    properties.update(
        {
            "project.groupId": group,
            "pom.groupId": group,
            "project.version": version,
            "project.artifactId": project.get("artifactId") or "",
            "project.parent.groupId": parent.get("groupId") or "",
            "project.parent.artifactId": parent.get("artifactId") or "",
            "project.parent.version": parent.get("version") or "",
        }
    )
    managed = {d.coordinates: d for d in inherited.managed_dependencies} if inherited else {}
    for dependency in _items(
        ((project.get("dependencyManagement") or {}).get("dependencies") or {}).get("dependency")
    ):
        parsed = MavenDependency(
            _expand(dependency.get("groupId"), properties),
            _expand(dependency.get("artifactId"), properties),
            _expand(dependency.get("scope", "compile"), properties),
            _expand(dependency.get("version"), properties),
        )
        managed[parsed.coordinates] = parsed
    dependencies = {d.coordinates: d for d in inherited.dependencies} if inherited else {}
    for dependency in _items((project.get("dependencies") or {}).get("dependency")):
        group_id = _expand(dependency.get("groupId"), properties)
        artifact_id = _expand(dependency.get("artifactId"), properties)
        managed_dependency = managed.get((group_id, artifact_id))
        parsed = MavenDependency(
            group_id,
            artifact_id,
            _expand(dependency.get("scope", "compile"), properties),
            _expand(dependency.get("version"), properties)
            or (managed_dependency.version if managed_dependency else ""),
        )
        dependencies[parsed.coordinates] = parsed
    plugins = list(inherited.plugins) if inherited else []
    for plugin in _items(((project.get("build") or {}).get("plugins") or {}).get("plugin")):
        plugins.append(MavenPlugin(plugin.get("artifactId") or ""))
    return MavenProject(
        group_id=_expand(group, properties),
        artifact_id=_expand(project.get("artifactId"), properties),
        properties=MappingProxyType(properties),
        dependencies=tuple(dependencies.values()),
        plugins=tuple(plugins),
        packaging=project.get("packaging", "jar") or "",
        managed_dependencies=tuple(managed.values()),
        modules=_modules(project),
    )


def _modules(project: dict[str, Any]) -> tuple[str, ...]:
    profiles = _items((project.get("profiles") or {}).get("profile"))
    names: list[str] = []
    for block in (project.get("modules"), *(profile.get("modules") for profile in profiles)):
        if isinstance(block, dict):
            entries = block.get("module")
            names.extend(
                entry.strip()
                for entry in (entries if isinstance(entries, list) else [entries])
                if isinstance(entry, str) and entry.strip()
            )
    return tuple(names)


def reactor_roots(directory: Path, *, cache: ExtractionCache | None = None) -> set[str] | None:
    """Module roots reachable from the root POM's <modules>; None without a root aggregator."""
    directory = directory.resolve()
    by_root = {
        path.parent.relative_to(directory).as_posix(): project
        for path, project in projects(directory, cache=cache)
    }
    if "." not in by_root or not by_root["."].modules:
        return None
    seen: set[str] = set()
    pending = ["."]
    while pending:
        root = pending.pop()
        if root in seen or root not in by_root:
            continue
        seen.add(root)
        for name in by_root[root].modules:
            child = Path(root, name)
            if ".." not in child.parts:
                pending.append(child.as_posix())
    return seen


def projects(
    directory: TargetPath, *, cache: ExtractionCache | None = None
) -> Iterator[tuple[Path, MavenProject]]:
    directory = Path(directory).resolve()
    if cache is not None:
        if directory not in cache.maven:
            cache.maven[directory] = tuple(_projects(directory))
        yield from cache.maven[directory]
        return
    yield from _projects(directory)


def _projects(directory: Path) -> Iterator[tuple[Path, MavenProject]]:
    documents: dict[Path, dict[str, Any]] = {}
    for path in sorted(directory.rglob("pom.xml")):
        if any(
            part in {".git", ".github", ".venv", "node_modules", "target", "build", "tests", "test"}
            for part in path.relative_to(directory).parts
        ):
            continue
        yield path, load_project(path, root=directory, documents=documents)
