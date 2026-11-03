"""Private configuration values and framework-neutral redacted summaries."""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from orchestrator.core.discovery.deployment import ContextInput

if TYPE_CHECKING:
    from orchestrator.core.discovery.kubernetes import KubernetesWorkload


def configuration_profile(
    target: Path, workload: "KubernetesWorkload", framework: str
) -> str | None:
    from orchestrator.core.discovery.config import read_config

    environment = dict(workload.environment)
    key = "SPRING_PROFILES_ACTIVE" if framework == "spring" else "QUARKUS_PROFILE"
    if key in environment:
        profile = environment[key]
    elif any(key.startswith(prefix) for prefix in workload.environment_unknown_prefixes):
        return None
    else:
        config = (
            read_config(target / workload.application) if workload.application is not None else {}
        )
        if "maze.unsupported-config" in config:
            return None
        profile = config.get(
            "spring.profiles.active" if framework == "spring" else "quarkus.profile",
            "default" if framework == "spring" else "prod",
        )
    return profile if profile is not None and re.fullmatch(r"[\w-]+", profile) else None


@dataclass(frozen=True, slots=True)
class MountedConfiguration:
    workload_id: str
    profile: str = field(repr=False)
    properties: tuple[tuple[str, str | None], ...] = field(repr=False)
    sources: tuple[str, ...]
    inputs: tuple[ContextInput, ...]
    limits: tuple[str, ...]
    framework: str


@dataclass(frozen=True, slots=True)
class MountedConfigurationSummary:
    workload_id: str
    property_keys: tuple[str, ...]
    unresolved_keys: tuple[str, ...]
    sources: tuple[str, ...]
    inputs: tuple[ContextInput, ...]
    limits: tuple[str, ...]
    framework: str


def mounted_configuration_summary(result: MountedConfiguration) -> MountedConfigurationSummary:
    return MountedConfigurationSummary(
        result.workload_id,
        tuple(k for k, _ in result.properties),
        tuple(k for k, value in result.properties if value is None),
        result.sources,
        result.inputs,
        result.limits,
        result.framework,
    )
