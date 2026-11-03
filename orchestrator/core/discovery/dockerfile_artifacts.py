"""Declared COPY path lineage; never inspect or claim ownership of registry bytes."""

import fnmatch
import posixpath
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ArtifactCopy:
    source: str
    destination: str
    directory: bool = False


def copied_sources(copies: tuple[ArtifactCopy, ...], path: str) -> tuple[str, ...]:
    sources = []
    for copy in copies:
        if copy.directory and path.startswith(copy.destination.rstrip("/") + "/"):
            sources.append(
                posixpath.normpath(
                    posixpath.join(copy.source, posixpath.relpath(path, copy.destination))
                )
            )
        elif fnmatch.fnmatchcase(path, copy.destination):
            sources.append(copy.source)
    return tuple(dict.fromkeys(sources))


@dataclass(frozen=True, slots=True)
class ArtifactOwnership:
    root: str | None = None
    inputs: tuple[str, ...] = ()
    limits: tuple[str, ...] = ()


def artifact_ownership(
    root: Path, copies: tuple[ArtifactCopy, ...], artifact: str | None, *, unresolved: bool = False
) -> ArtifactOwnership:
    if artifact is None:
        return ArtifactOwnership()
    if unresolved:
        return ArtifactOwnership(limits=("artifact_ownership_unknown",))
    from orchestrator.core.discovery.dockerfile import local_input

    sources = copied_sources(copies, artifact)
    owners = set()
    inputs: list[str] = []
    unknown = False
    for source in sources:
        match = re.fullmatch(r"(?:(.*)/)?(?:target|build/libs)/.+", source)
        module = match[1] or "." if match else None
        markers = (
            tuple(
                local_input(root, root / module / name)
                for name in ("pom.xml", "build.gradle", "build.gradle.kts")
                if (root / module / name).is_file()
            )
            if module is not None
            else ()
        )
        if not markers:
            unknown = True
            continue
        owners.add(module)
        inputs.extend(p.relative_to(root).as_posix() for p in markers)
    if len(owners) == 1 and not unknown:
        return ArtifactOwnership(next(iter(owners)), tuple(sorted(set(inputs))))
    limits = (
        ("artifact_ownership_ambiguous",) if len(owners) > 1 else ("artifact_ownership_unknown",)
    )
    return ArtifactOwnership(inputs=tuple(sorted(set(inputs))), limits=limits)
