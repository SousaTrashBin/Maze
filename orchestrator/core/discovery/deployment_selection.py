"""Inventory deployment candidates without executing or combining deployments."""

import hashlib
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml

from orchestrator.core.discovery.compose import COMPOSE_NAMES, IGNORED
from orchestrator.core.discovery.compose_assembly import companion_files, load_layers, merge_layers
from orchestrator.core.discovery.deployment import ContextInput
from orchestrator.core.yaml_input import BoundedYamlLoader


class DeploymentKind(StrEnum):
    COMPOSE = "compose"
    KUBERNETES = "kubernetes"


@dataclass(frozen=True, slots=True)
class DeploymentSelection:
    """Input candidate; eligibility permits a unique automatic enrichment attempt."""

    id: str
    kind: DeploymentKind
    location: str
    inputs: tuple[ContextInput, ...]
    limits: tuple[str, ...]
    files: tuple[str, ...] = ()
    profiles: tuple[str, ...] = ()
    automatic_context_eligible: bool = field(default=False, kw_only=True)
    fingerprint: str = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "fingerprint",
            hashlib.sha256(
                json.dumps(
                    {
                        "inputs": [(i.path, i.sha256) for i in self.inputs],
                        "files": self.files,
                        "profiles": self.profiles,
                    }
                ).encode()
            ).hexdigest(),
        )


_KUBERNETES_KINDS = frozenset(
    {
        "Pod",
        "Deployment",
        "StatefulSet",
        "DaemonSet",
        "Job",
        "CronJob",
        "Service",
        "ConfigMap",
        "Secret",
        "Ingress",
        "IngressClass",
        "Namespace",
        "List",
    }
)


@dataclass(frozen=True, slots=True)
class _KubernetesDeclarations:
    identities: frozenset[tuple[str, str, str]]
    workloads: frozenset[tuple[str, str, str]]
    has_workload: bool
    unambiguous: bool


def _kubernetes_declarations(documents: tuple[Any, ...]) -> _KubernetesDeclarations:
    identities: set[tuple[str, str, str]] = set()
    workloads: set[tuple[str, str, str]] = set()
    has_workload = False
    unambiguous = True
    pending = [(document, 0) for document in documents]
    while pending:
        document, depth = pending.pop()
        if document is None:
            continue
        if not isinstance(document, dict) or depth > 32:
            unambiguous = False
            continue
        kind = document.get("kind")
        if kind == "List":
            items = document.get("items")
            if not isinstance(items, list):
                unambiguous = False
            else:
                pending.extend((item, depth + 1) for item in items)
            continue
        workload = isinstance(kind, str) and kind in {
            "Pod",
            "Deployment",
            "StatefulSet",
            "DaemonSet",
            "Job",
            "CronJob",
        }
        has_workload |= workload
        metadata = document.get("metadata")
        if not isinstance(metadata, dict):
            unambiguous = False
            continue
        name, namespace = metadata.get("name"), metadata.get("namespace", "default")
        if (
            not isinstance(kind, str)
            or not isinstance(name, str)
            or not isinstance(namespace, str)
            or not all(value and "/" not in value for value in (kind, name, namespace))
        ):
            unambiguous = False
            continue
        identity = (namespace, kind, name)
        if identity in identities:
            unambiguous = False
        identities.add(identity)
        spec = document.get("spec")
        if workload and isinstance(spec, dict):
            if not isinstance(document.get("apiVersion"), str) or not document["apiVersion"]:
                continue
            # A container-only strategic-merge patch is not an independent workload.
            if kind in {"Deployment", "StatefulSet", "DaemonSet"} and (
                not isinstance(spec.get("selector"), dict) or not spec["selector"]
            ):
                continue
            if kind == "StatefulSet" and not (
                isinstance(spec.get("serviceName"), str) and spec["serviceName"]
            ):
                continue
            if kind == "CronJob" and not (
                isinstance(spec.get("schedule"), str) and spec["schedule"]
            ):
                continue
            for key in (
                ("jobTemplate", "spec", "template", "spec")
                if kind == "CronJob"
                else ()
                if kind == "Pod"
                else ("template", "spec")
            ):
                spec = spec.get(key) if isinstance(spec, dict) else None
            containers = spec.get("containers") if isinstance(spec, dict) else None
            if (
                isinstance(containers, list)
                and containers
                and all(
                    isinstance(container, dict)
                    and all(
                        isinstance(container.get(key), str) and container[key]
                        for key in ("name", "image")
                    )
                    for container in containers
                )
            ):
                workloads.add(identity)
    return _KubernetesDeclarations(
        frozenset(identities), frozenset(workloads), has_workload, unambiguous
    )


def _kubernetes_variants(
    candidate: DeploymentSelection, documents: dict[str, tuple[Any, ...]]
) -> tuple[DeploymentSelection, ...]:
    declarations = {
        item.path: _kubernetes_declarations(documents[item.path]) for item in candidate.inputs
    }
    owners: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    for path, facts in declarations.items():
        for identity in facts.workloads:
            owners[identity].add(path)
    if not any(len(paths) > 1 for paths in owners.values()):
        return (candidate,)
    full = tuple(item for item in candidate.inputs if declarations[item.path].workloads)
    full_identities = set().union(*(declarations[item.path].identities for item in full))
    fragments = tuple(item for item in candidate.inputs if item not in full)
    counts = Counter(
        identity for item in fragments for identity in declarations[item.path].identities
    )
    shared = tuple(
        item
        for item in fragments
        if declarations[item.path].unambiguous
        and not declarations[item.path].has_workload
        and declarations[item.path].identities
        and all(
            identity not in full_identities and counts[identity] == 1
            for identity in declarations[item.path].identities
        )
    )
    excluded = tuple(item.path for item in fragments if item not in shared)
    limits = (
        *candidate.limits,
        "Alternative complete workload files are separate deployment candidates.",
    )
    if excluded:
        limits += ("Shared fragments cannot be safely combined: " + ", ".join(excluded),)
    return tuple(
        DeploymentSelection(
            "kubernetes-" + hashlib.sha256(item.path.encode()).hexdigest()[:12],
            DeploymentKind.KUBERNETES,
            item.path,
            tuple(sorted((item, *shared), key=lambda source: source.path)),
            limits,
            tuple(sorted(source.path for source in (item, *shared))),
        )
        for item in full
    )


def deployment_selections(target: Path) -> tuple[DeploymentSelection, ...]:
    """Return candidates only; assembly/profile selection still needs resolution."""
    target = target.resolve()
    groups: dict[tuple[DeploymentKind, str], list[ContextInput]] = {}
    kubernetes_documents: dict[str, tuple[Any, ...]] = {}
    for path in sorted(target.rglob("*")):
        relative = path.relative_to(target)
        if any(p in IGNORED or p.startswith(".") for p in relative.parts[:-1]):
            continue
        compose = path.name in COMPOSE_NAMES
        if not compose and path.suffix not in {".yaml", ".yml"}:
            continue
        if path.is_symlink() or not path.resolve().is_relative_to(target):
            raise ValueError("Deployment input contains symbolic links")
        if not path.is_file():
            continue
        raw = path.read_bytes()
        text = raw.decode("utf-8")
        if not compose and not (
            re.search(r"^apiVersion\s*:", text, re.MULTILINE)
            and re.search(r"^kind\s*:", text, re.MULTILINE)
        ):
            continue
        try:
            documents = tuple(yaml.load_all(text, Loader=BoundedYamlLoader))
        except yaml.YAMLError as exc:
            raise ValueError(f"Malformed deployment input: {relative}") from exc
        if compose:
            if len(documents) != 1 or not isinstance(documents[0], dict):
                raise ValueError(f"Invalid Compose declaration: {relative}")
            kind, location = DeploymentKind.COMPOSE, relative.as_posix()
        elif any(
            isinstance(d, dict)
            and isinstance(d.get("kind"), str)
            and d["kind"] in _KUBERNETES_KINDS
            for d in documents
        ):
            kind, location = DeploymentKind.KUBERNETES, relative.parent.as_posix()
            kubernetes_documents[relative.as_posix()] = documents
        else:
            continue
        groups.setdefault((kind, location), []).append(
            ContextInput(relative.as_posix(), hashlib.sha256(raw).hexdigest())
        )
    for (kind, location), inputs in groups.items():
        if kind is DeploymentKind.COMPOSE:
            for path in companion_files(target, target / location):
                inputs.append(
                    ContextInput(
                        path.relative_to(target).as_posix(),
                        hashlib.sha256(path.read_bytes()).hexdigest(),
                    )
                )
    result = list(
        DeploymentSelection(
            f"{kind.value}-{hashlib.sha256(location.encode()).hexdigest()[:12]}",
            kind,
            location,
            tuple(inputs),
            (
                "Inventory candidate only; deployment assembly, profiles and ownership are not resolved.",
            ),
            automatic_context_eligible=True,
        )
        for (kind, location), inputs in sorted(groups.items())
    )
    signatures = {
        (tuple(i.path for i in candidate.inputs), candidate.profiles)
        for candidate in result
        if candidate.kind is DeploymentKind.COMPOSE
    }
    expanded: list[DeploymentSelection] = []
    for candidate in result:
        if candidate.kind is not DeploymentKind.COMPOSE:
            expanded.extend(_kubernetes_variants(candidate, kubernetes_documents))
            continue
        files = candidate.files or tuple(i.path for i in candidate.inputs)
        layers = load_layers(target, tuple(target / p for p in files))
        inputs = list(candidate.inputs)
        for env_path in dict.fromkeys(p for layer in layers for p in layer.inputs):
            if env_path not in {i.path for i in inputs}:
                inputs.append(
                    ContextInput(
                        env_path, hashlib.sha256((target / env_path).read_bytes()).hexdigest()
                    )
                )
        candidate = replace(candidate, files=files, inputs=tuple(inputs))
        expanded.append(candidate)
        if candidate.profiles:
            continue
        data = merge_layers(layers)
        declared = set()
        for service in (data.get("services") or {}).values():
            if isinstance(service, dict):
                profiles = service.get("profiles", [])
                if not isinstance(profiles, list) or not all(isinstance(p, str) for p in profiles):
                    raise ValueError("Compose profiles must be literal strings")
                declared.update(profiles)
        for profile in sorted(declared):
            identifier = (
                "compose-"
                + hashlib.sha256((candidate.id + ":" + profile).encode()).hexdigest()[:12]
            )
            if (files, (profile,)) not in signatures:
                signatures.add((files, (profile,)))
                expanded.append(
                    DeploymentSelection(
                        identifier,
                        candidate.kind,
                        candidate.location,
                        candidate.inputs,
                        (),
                        files,
                        (profile,),
                        automatic_context_eligible=True,
                    )
                )
    return tuple(expanded)
