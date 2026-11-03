"""Resolve literal SQLite paths through Compose mounts without reading databases."""

from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.compose import read_compose
from orchestrator.core.discovery.services import Service, owner
from orchestrator.core.presentation import SourceExcerpt


@dataclass(frozen=True, slots=True)
class SQLiteReference:
    service: str
    identity: str
    file: str
    sources: tuple[SourceExcerpt, ...] = ()


def sqlite_references(
    target: Path, inventory: tuple[Service, ...], *, cache: ExtractionCache | None = None
) -> tuple[tuple[SQLiteReference, ...], tuple[CoverageIssue, ...]]:
    references = []
    coverage = []
    for service in read_compose(target, cache=cache).services:
        if service.root is None:
            continue
        name = owner(service.root, inventory)
        if name is None:
            continue
        for key, raw_value in service.environment:
            if "DB" not in key.upper() and "DATABASE" not in key.upper():
                continue
            value = raw_value.removeprefix("sqlite:///")
            if not value.lower().endswith((".db", ".sqlite", ".sqlite3")):
                continue
            path = PurePosixPath(value)
            if not path.is_absolute() or ".." in path.parts:
                coverage.append(
                    CoverageIssue(
                        CoverageReason.UNKNOWN_SCHEMA,
                        service.file,
                        1,
                        "SQLite path is relative or traverses parents; storage identity is unknown.",
                    )
                )
                continue
            mounts = [v for v in service.volumes if path.is_relative_to(PurePosixPath(v.target))]
            if not mounts:
                continue  # Container-local files are not shared across service containers.
            mount = max(mounts, key=lambda v: len(PurePosixPath(v.target).parts))
            suffix = path.relative_to(PurePosixPath(mount.target))
            if mount.source is None:
                continue  # Anonymous volumes have distinct identities.
            if mount.type == "bind":
                host = (target / Path(service.file).parent / mount.source / str(suffix)).resolve()
                if mount.source.startswith("~") or not host.is_relative_to(target):
                    coverage.append(
                        CoverageIssue(
                            CoverageReason.UNKNOWN_SCHEMA,
                            service.file,
                            1,
                            "SQLite bind source is outside the repository or uses home expansion.",
                        )
                    )
                    continue
                identity = "sqlite:bind:" + host.relative_to(target).as_posix()
            elif mount.type == "volume":
                if not service.volume_identity_supported:
                    coverage.append(
                        CoverageIssue(
                            CoverageReason.UNSUPPORTED,
                            service.file,
                            1,
                            "Named SQLite volume uses project/name/external overrides; identity is unknown.",
                        )
                    )
                    continue
                identity = (
                    f"sqlite:volume:{Path(service.file).parent.as_posix()}:{mount.source}/{suffix}"
                )
            else:
                coverage.append(
                    CoverageIssue(
                        CoverageReason.UNSUPPORTED,
                        service.file,
                        1,
                        "SQLite mount type cannot be resolved statically.",
                    )
                )
                continue
            environment_source = next(
                (
                    s
                    for k, v, s in reversed(service.environment_sources)
                    if k == key and v == raw_value
                ),
                None,
            )
            mount_source = mount.declaration
            excerpts = tuple(
                replace(s, label=name) for s in (environment_source, mount_source) if s is not None
            )
            references.append(SQLiteReference(name, identity, service.file, excerpts))
    return tuple(references), tuple(coverage)
