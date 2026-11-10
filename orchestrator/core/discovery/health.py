"""Safe declaration states; health commands and probe endpoints never leave ingestion."""

import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orchestrator.core.coverage import CoverageIssue, CoverageReason

if TYPE_CHECKING:
    from orchestrator.core.analysis.cache import ExtractionCache
    from orchestrator.core.discovery.services import Service


class HealthState(StrEnum):
    DECLARED = "declared"
    DISABLED = "disabled"
    ABSENT = "absent"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class HealthCheck:
    state: HealthState = HealthState.UNKNOWN
    file: str = ""
    line: int = 0
    kind: str = "container-healthcheck"


@dataclass(frozen=True, slots=True)
class HealthDeployment:
    service: str
    subject: str
    checks: tuple[HealthCheck, ...]


@dataclass(frozen=True, slots=True)
class HealthInventory:
    deployments: tuple[HealthDeployment, ...] = ()
    coverage: tuple[CoverageIssue, ...] = ()


def _unresolved(value: Any) -> bool:
    if isinstance(value, str):
        return "${MAZE_UNRESOLVED}" in value
    if isinstance(value, dict):
        return any(_unresolved(v) for v in value.values())
    return isinstance(value, list) and any(_unresolved(v) for v in value)


def compose_health(value: Any, inherited: HealthCheck, file: str, line: int = 0) -> HealthCheck:
    unknown = HealthCheck(HealthState.UNKNOWN, file, line)
    if not isinstance(value, dict):
        return unknown
    disable = value.get("disable", False)
    if type(disable) is not bool:
        return unknown
    if disable:
        return HealthCheck(HealthState.DISABLED, file, line)
    test = value.get("test")
    if isinstance(test, list) and test == ["NONE"]:
        return HealthCheck(HealthState.DISABLED, file, line)
    if _unresolved(value):
        return unknown
    if test is None or test == []:
        return inherited
    if isinstance(test, str) and test.strip():
        return HealthCheck(HealthState.DECLARED, file, line)
    if (
        isinstance(test, list)
        and len(test) > 1
        and isinstance(test[0], str)
        and test[0] in {"CMD", "CMD-SHELL"}
        and all(isinstance(t, str) for t in test)
        and any(t.strip() for t in test[1:])
    ):
        return HealthCheck(HealthState.DECLARED, file, line)
    return unknown


def container_probes(container: dict[str, Any], file: str) -> tuple[HealthCheck, ...]:
    facts = []
    for key in ("livenessProbe", "readinessProbe", "startupProbe"):
        state = HealthState.ABSENT if key not in container else HealthState.UNKNOWN
        value = container.get(key)
        if isinstance(value, dict):
            handlers = [k for k in ("exec", "httpGet", "tcpSocket", "grpc") if k in value]
            if len(handlers) == 1 and isinstance(value[handlers[0]], dict):
                handler = handlers[0]
                fields = value[handler]
                port = fields.get("port")
                command = fields.get("command")
                if handler == "exec":
                    valid = (
                        isinstance(command, list)
                        and bool(command)
                        and all(isinstance(t, str) and t for t in command)
                    )
                else:
                    valid = (
                        type(port) is int
                        and 1 <= port <= 65535
                        or handler != "grpc"
                        and isinstance(port, str)
                        and bool(re.fullmatch(r"[a-z][a-z0-9-]*", port))
                    )
                if valid:
                    state = HealthState.DECLARED
        facts.append(HealthCheck(state, file, 0, key))
    return tuple(facts)


def extract_health(
    target: Path, services: tuple["Service", ...], cache: "ExtractionCache"
) -> HealthInventory:
    from orchestrator.core.discovery.compose import read_compose
    from orchestrator.core.discovery.deployment_selection import (
        DeploymentKind,
        deployment_selections,
    )
    from orchestrator.core.discovery.kubernetes import read_kubernetes

    context = cache.deployment_context
    if context is None:
        return HealthInventory(
            coverage=(
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    ".",
                    0,
                    "No unambiguous selected deployment; health declarations are unknown.",
                ),
            )
        )
    owners = {s.root: s.name for s in services if s.root in {c.root for c in context.services}}
    deployments = []
    gaps = []
    try:
        if context.compose_files:
            for binding in read_compose(target, cache=cache).services:
                if binding.root in owners:
                    deployments.append(
                        HealthDeployment(
                            owners[binding.root], f"compose:{binding.name}", (binding.health,)
                        )
                    )
        else:
            selected = {i.path for i in context.inputs}
            candidates = [
                s
                for s in deployment_selections(target)
                if s.kind is DeploymentKind.KUBERNETES and {i.path for i in s.inputs} == selected
            ]
            if len(candidates) != 1:
                return HealthInventory(
                    coverage=(
                        CoverageIssue(
                            CoverageReason.UNSUPPORTED,
                            ".",
                            0,
                            "Selected Kubernetes workload set is unresolved; health declarations are unknown.",
                        ),
                    )
                )
            for workload in read_kubernetes(target, scenarios=(candidates[0],)).workloads:
                if workload.application in owners:
                    deployments.append(
                        HealthDeployment(owners[workload.application], workload.id, workload.health)
                    )
    except ValueError:
        return HealthInventory(
            coverage=(
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    ".",
                    0,
                    "Selected health declaration inputs are malformed or unsupported.",
                ),
            )
        )
    measured = {d.service for d in deployments}
    for root, name in owners.items():
        if name not in measured:
            gaps.append(
                CoverageIssue(
                    CoverageReason.AMBIGUOUS_SERVICE,
                    root,
                    0,
                    "Selected application container health declarations are unavailable; sibling/sidecar probes are not reused.",
                )
            )
    if not deployments and not gaps:
        gaps.append(
            CoverageIssue(
                CoverageReason.UNSUPPORTED,
                ".",
                0,
                "No source-owned selected application container is available for health review.",
            )
        )
    return HealthInventory(tuple(deployments), tuple(gaps))
