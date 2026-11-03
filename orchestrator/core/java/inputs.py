"""Owned Java source and project-local source dependencies; no target bytecode."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from orchestrator.core.discovery.services import IGNORED, Service
from orchestrator.core.tooling.toolchain import java_runtime_version, tool_versions

if TYPE_CHECKING:
    from orchestrator.core.discovery.inventory import ProjectInventory


@dataclass(frozen=True, slots=True)
class JavaInputIdentity:
    path: str
    sha256: str


@dataclass(frozen=True, slots=True)
class JavaAnalysisInputs:
    service: str
    source_roots: tuple[str, ...]
    sources: tuple[JavaInputIdentity, ...]
    resolution_sources: tuple[JavaInputIdentity, ...] = ()
    analyzer: str = ""
    java_runtime: str = ""

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(
            json.dumps(asdict(self), sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()


def local_path(root: Path, relative: str) -> Path:
    if (
        not isinstance(relative, str)
        or not relative
        or Path(relative).is_absolute()
        or ".." in Path(relative).parts
        or Path(relative).as_posix() != relative
    ):
        raise ValueError("Java inputs must be canonical source-relative paths without traversal")
    path = root / relative
    if not path.resolve().is_relative_to(root) or any(
        p.is_symlink() for p in (path, *path.parents) if p.is_relative_to(root)
    ):
        raise ValueError("Java input escapes source or contains symbolic links")
    return path


def input_identity(root: Path, relative: str) -> JavaInputIdentity:
    path = local_path(root, relative)
    if not path.is_file():
        raise ValueError(f"Missing Java input: {relative}")
    return JavaInputIdentity(relative, hashlib.sha256(path.read_bytes()).hexdigest())


def source_inputs(
    root: Path,
    services: tuple[Service, ...],
    *,
    inventory: ProjectInventory | None = None,
    file_hashes: Mapping[str, str] | None = None,
) -> tuple[JavaAnalysisInputs, ...]:
    from orchestrator.core.analysis.cache import ExtractionCache
    from orchestrator.core.discovery.inventory import ModuleRole, project_inventory

    if inventory is None:
        inventory = project_inventory(root, cache=ExtractionCache(root))
    modules = {module.root: module for module in inventory.modules}
    identities: dict[str, JavaInputIdentity] = {}
    shared_sources: dict[str, tuple[list[Path], list[Path]]] = {}
    owners = {Path(service.root): service.name for service in reversed(services)}
    result = []
    runtime = ""
    version = dict(tool_versions())["javaparser"]

    def identity(path: Path) -> JavaInputIdentity:
        relative = path.relative_to(root).as_posix()
        if relative not in identities:
            if file_hashes is None:
                identities[relative] = input_identity(root, relative)
            else:
                if not local_path(root, relative).is_file():
                    raise ValueError(f"Missing Java input: {relative}")
                if relative not in file_hashes:
                    raise ValueError(f"Missing captured Java input: {relative}")
                identities[relative] = JavaInputIdentity(relative, file_hashes[relative])
        return identities[relative]

    def owned(path: Path, name: str) -> bool:
        relative = path.relative_to(root)
        for ancestor in (relative, *relative.parents):
            if ancestor in owners:
                return owners[ancestor] == name
        return False

    def files_and_roots(directory: Path, service: Service | None) -> tuple[list[Path], list[Path]]:
        files: list[Path] = []
        roots: list[Path] = []
        for current, directories, filenames in directory.walk():
            directories[:] = [
                name
                for name in directories
                if name not in IGNORED
                and not name.startswith(".")
                and (service is None or owned(current / name, service.name))
            ]
            if current.parts[-3:] == ("src", "main", "java"):
                roots.append(current)
            files.extend(
                current / name
                for name in filenames
                if name.endswith(".java") and not name.startswith(".")
            )
        return files, roots

    for service in services:
        files, roots = files_and_roots(local_path(root, service.root), service)
        module = modules.get(service.root)
        pending = list(module.project_dependencies) if module else []
        seen: set[str] = set()
        resolution: list[Path] = []
        while pending:
            dependency = pending.pop()
            if dependency in seen:
                continue
            seen.add(dependency)
            shared = modules.get(dependency)
            if shared is None or shared.role is not ModuleRole.LIBRARY:
                continue
            if dependency not in shared_sources:
                shared_sources[dependency] = files_and_roots(local_path(root, dependency), None)
            shared_files, shared_roots = shared_sources[dependency]
            resolution.extend(shared_files)
            roots.extend(shared_roots)
            pending.extend(shared.project_dependencies)
        if files and not runtime:
            runtime = java_runtime_version()
        result.append(
            JavaAnalysisInputs(
                service.name,
                tuple(path.relative_to(root).as_posix() for path in sorted(set(roots))),
                tuple(identity(path) for path in sorted(files)),
                tuple(identity(path) for path in sorted(set(resolution))),
                version,
                runtime if files else "",
            )
        )
    return tuple(result)


def verify_inputs(
    root: Path,
    inputs: tuple[JavaAnalysisInputs, ...],
    services: tuple[Service, ...],
    *,
    file_hashes: Mapping[str, str] | None = None,
) -> None:
    """Validate ingestion-local inputs; consumers never re-open the captured source."""
    if tuple(item.service for item in inputs) != tuple(service.name for service in services):
        raise ValueError("Java source service inventory is inconsistent")
    for item in inputs:
        for source in (*item.sources, *item.resolution_sources):
            if not source.path.endswith(".java"):
                raise ValueError("Java source input changed during ingestion")
            if file_hashes is None:
                expected = input_identity(root, source.path)
            else:
                if source.path not in file_hashes:
                    raise ValueError("Java input is not part of the captured source")
                if not local_path(root, source.path).is_file():
                    raise ValueError(f"Missing Java input: {source.path}")
                expected = JavaInputIdentity(source.path, file_hashes[source.path])
            if expected != source:
                raise ValueError("Java source input changed during ingestion")
