"""Discover declared mounted defaults, keeping incomplete container namespaces explicit."""

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from orchestrator.core.discovery.kubernetes import KubernetesWorkload


@dataclass(frozen=True, slots=True)
class DefaultConfigurationLocations:
    files: tuple[str, ...]
    complete: bool
    limits: tuple[str, ...]


def default_configuration_locations(
    workload: "KubernetesWorkload",
    framework: str,
    profile: str,
) -> DefaultConfigurationLocations:
    directory = workload.working_directory
    if directory is None:
        return DefaultConfigurationLocations((), False, ("working_directory_unresolved",))
    root = PurePosixPath(directory)
    limits: set[str] = set()

    def covered(path: str) -> bool:
        known = any(
            m.covered_directory is not None
            and not m.limits
            and (
                path == m.covered_directory
                or path.startswith(m.covered_directory.rstrip("/") + "/")
            )
            for m in workload.mounts
        )
        unknown = any(
            m.key is None
            and m.covered_directory is None
            and (
                path == m.path
                or path.startswith(m.path.rstrip("/") + "/")
                or m.path.startswith(path.rstrip("/") + "/")
            )
            for m in workload.mounts
        )
        return known and not unknown

    files = {m.path for m in workload.mounts if m.key is not None}
    if framework == "quarkus":
        folder = str(root / "config")
        bases = tuple(
            str(root / "config" / ("application" + suffix))
            for suffix in (".properties", ".yaml", ".yml")
        )
        if not covered(folder) or not covered(str(root)):
            limits.add("default_namespace_unresolved")
        if str(root / ".env") in files:
            limits.add("default_dotenv_unsupported")
        return DefaultConfigurationLocations(
            tuple(p for p in bases if p in files), not limits, tuple(sorted(limits))
        )
    if framework != "spring":
        raise ValueError("Unsupported default configuration framework")
    folders = [str(root), str(root / "config")]
    folders.extend(
        sorted(
            {
                str(PurePosixPath(p).parent)
                for p in files
                if PurePosixPath(p).parent.parent == root / "config"
            }
        )
    )
    if any(not covered(folder) for folder in folders):
        limits.add("default_namespace_unresolved")
    result = []
    for selected in ("application", "application-" + profile):
        for folder in folders:
            candidates = [
                str(PurePosixPath(folder) / (selected + ext))
                for ext in (".properties", ".yaml", ".yml")
            ]
            present = [p for p in candidates if p in files]
            if len(present) > 1:
                limits.add("default_formats_ambiguous")
            result.extend(present)
    return DefaultConfigurationLocations(tuple(result), not limits, tuple(sorted(limits)))
