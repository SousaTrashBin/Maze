"""Private configuration values from mounted sources."""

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
