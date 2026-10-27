"""Portable, service-owned inputs to static Java type resolution; no build invocation."""

import hashlib
import json
import zipfile
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path

from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.services import IGNORED, Service
from orchestrator.core.tooling.toolchain import java_runtime_version, tool_versions


class JavaResolutionState(StrEnum):
    SOURCE_ONLY = "source_only"
    SUPPLIED = "supplied"
    PARTIAL = "partial"


@dataclass(frozen=True, slots=True)
class JavaInputIdentity:
    path: str
    sha256: str


@dataclass(frozen=True, slots=True)
class JavaDependencyArtifact:
    path: str
    sha256: str
    coordinate: str


@dataclass(frozen=True, slots=True)
class JavaResolutionContext:
    state: JavaResolutionState = JavaResolutionState.SOURCE_ONLY
    scope: str = "compile"
    profiles: tuple[str, ...] = ()
    tool: str = "none"
    tool_version: str = "none"
    plugin: str = "none"
    plugin_version: str = "none"
    preparation: str = "No dependency preparation performed"
    detail: str = "Target dependencies were not supplied"
    build_inputs: tuple[JavaInputIdentity, ...] = ()


@dataclass(frozen=True, slots=True)
class JavaAnalysisInputs:
    service: str
    source_roots: tuple[str, ...]
    sources: tuple[JavaInputIdentity, ...]
    dependencies: tuple[JavaDependencyArtifact, ...] = ()
    resolution: JavaResolutionContext = JavaResolutionContext()
    manifest: JavaInputIdentity | None = None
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


def source_inputs(root: Path, services: tuple[Service, ...]) -> tuple[JavaAnalysisInputs, ...]:
    result = []
    runtime = ""
    owners = {Path(service.root): service.name for service in reversed(services)}

    def owned(path: Path, name: str) -> bool:
        relative = path.relative_to(root)
        for ancestor in (relative, *relative.parents):
            if ancestor in owners:
                return owners[ancestor] == name
        return False

    for service in services:
        directory = local_path(root, service.root)
        java_files: list[Path] = []
        java_roots: list[Path] = []
        for current, directories, filenames in directory.walk():
            directories[:] = [
                name
                for name in directories
                if name not in IGNORED
                and not name.startswith(".")
                and owned(current / name, service.name)
            ]
            if current != directory and current.parts[-3:] == ("src", "main", "java"):
                java_roots.append(current)
            java_files.extend(
                current / name
                for name in filenames
                if name.endswith(".java") and not name.startswith(".")
            )
        files = tuple(p.relative_to(root).as_posix() for p in sorted(java_files))
        roots = tuple(p.relative_to(root).as_posix() for p in sorted(java_roots))
        if files and not runtime:
            runtime = java_runtime_version()
        result.append(
            JavaAnalysisInputs(
                service.name,
                roots,
                tuple(input_identity(root, p) for p in files),
                analyzer=dict(tool_versions())["javaparser"],
                java_runtime=runtime if files else "",
            )
        )
    return tuple(result)


def validate_dependencies(
    root: Path, inputs: JavaAnalysisInputs, *, inspect_archives: bool = True
) -> None:
    """Reject ambiguous JAR definitions rather than relying on accidental shadowing."""
    paths: set[str] = set()
    classes: set[str] = set()
    for artifact in inputs.dependencies:
        if artifact.path in paths or not artifact.coordinate.strip():
            raise ValueError("Duplicate Java dependency path or missing artifact identity")
        paths.add(artifact.path)
        if input_identity(root, artifact.path).sha256 != artifact.sha256:
            raise ValueError(f"Java dependency changed: {artifact.path}; rerun preparation")
        if Path(artifact.path).suffix != ".jar":
            raise ValueError("Java dependencies must be JAR files")
        if not inspect_archives:
            continue
        try:
            with zipfile.ZipFile(root / artifact.path) as jar:
                names = jar.namelist()
                if len(names) != len(set(names)) or jar.testzip() is not None:
                    raise ValueError("Duplicate or damaged JAR entries")
                for name in names:
                    if not name.endswith(".class"):
                        continue
                    if name.startswith(("META-INF/versions/", "BOOT-INF/", "WEB-INF/")):
                        raise ValueError(
                            "Multi-release and executable/embedded class JARs unsupported"
                        )
                    if name == "module-info.class":
                        continue
                    if name.startswith("/") or ".." in Path(name).parts:
                        raise ValueError("Invalid JAR class path")
                    # JavaParser canonicalizes nested class names using dots.
                    identity = name[:-6].replace("/", ".").replace("$", ".")
                    if identity in classes:
                        raise ValueError(f"Ambiguous Java dependency class: {identity}")
                    classes.add(identity)
                    if jar.read(name)[:4] != b"\xca\xfe\xba\xbe":
                        raise ValueError(f"Malformed class entry: {name}")
        except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
            raise ValueError(f"Invalid Java dependency JAR: {artifact.path}") from exc


def verify_inputs(
    root: Path, inputs: tuple[JavaAnalysisInputs, ...], services: tuple[Service, ...]
) -> None:
    expected = source_inputs(root, services)
    if tuple(i.service for i in inputs) != tuple(i.service for i in expected):
        raise ValueError("Java analysis input service inventory is inconsistent")
    for actual, source in zip(inputs, expected, strict=True):
        if (
            actual.source_roots != source.source_roots
            or actual.sources != source.sources
            or actual.analyzer != source.analyzer
            or actual.java_runtime != source.java_runtime
        ):
            raise ValueError("Java source/analyzer inputs changed; rerun preparation")
        validate_dependencies(root, actual, inspect_archives=False)
        for identity in (
            *actual.resolution.build_inputs,
            *((actual.manifest,) if actual.manifest else ()),
        ):
            if input_identity(root, identity.path) != identity:
                raise ValueError("Java resolution inputs changed; rerun preparation")


def dependency_coverage(inputs: JavaAnalysisInputs) -> tuple[CoverageIssue, ...]:
    if inputs.resolution.state is not JavaResolutionState.PARTIAL:
        return ()
    return (
        CoverageIssue(
            CoverageReason.UNSUPPORTED_SOURCE,
            inputs.manifest.path if inputs.manifest else inputs.sources[0].path,
            1,
            f"{inputs.service}: Dependency preparation is partial: {inputs.resolution.detail}",
        ),
    )
