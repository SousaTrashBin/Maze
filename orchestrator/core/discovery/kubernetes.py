"""Read local Kubernetes context; no cluster access or communication inference."""

import base64
import binascii
import hashlib
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

import yaml

from orchestrator.core.discovery.container_launch import java_launch, launch_tokens
from orchestrator.core.discovery.deployment import ContextInput
from orchestrator.core.discovery.deployment_selection import (
    DeploymentKind,
    DeploymentSelection,
    deployment_selections,
)
from orchestrator.core.discovery.dockerfile import (
    literal_working_directory,
    local_input,
    read_dockerfile,
)
from orchestrator.core.discovery.dockerfile_artifacts import artifact_ownership
from orchestrator.core.discovery.health import HealthCheck, container_probes
from orchestrator.core.discovery.image_recipes import image_key, image_recipes
from orchestrator.core.discovery.kubernetes_ingress import KubernetesIngressRoute, ingress_routes
from orchestrator.core.discovery.kubernetes_mounts import (
    ConfigurationData,
    ConfigurationMount,
    configuration_mounts,
)
from orchestrator.core.discovery.kubernetes_ports import (
    ContainerPort,
    ServicePortBinding,
    container_ports,
    service_ports,
)
from orchestrator.core.discovery.quarkus_images import quarkus_images
from orchestrator.core.source import contained
from orchestrator.core.yaml_input import BoundedYamlLoader


@dataclass(frozen=True, slots=True)
class KubernetesWorkload:
    id: str
    scenario_id: str
    namespace: str
    kind: str
    name: str
    container: str
    file: str
    image: str | None
    labels: tuple[tuple[str, str], ...]
    environment: tuple[tuple[str, str | None], ...] = field(repr=False)
    inputs: tuple[ContextInput, ...]
    limits: tuple[str, ...]
    application: str | None = None
    ownership_origin: str | None = None
    dockerfile: str | None = None
    ports: tuple[ContainerPort, ...] = ()
    mounts: tuple[ConfigurationMount, ...] = ()
    environment_unknown_prefixes: tuple[str, ...] = ()
    working_directory: str | None = None
    health: tuple[HealthCheck, ...] = ()


@dataclass(frozen=True, slots=True)
class KubernetesServiceBinding:
    scenario_id: str
    namespace: str
    name: str
    file: str
    targets: tuple[str, ...]
    aliases: tuple[str, ...]
    limits: tuple[str, ...]
    ports: tuple[ServicePortBinding, ...] = ()


@dataclass(frozen=True, slots=True)
class KubernetesInventory:
    workloads: tuple[KubernetesWorkload, ...]
    services: tuple[KubernetesServiceBinding, ...]
    ingresses: tuple[KubernetesIngressRoute, ...] = ()


@dataclass(frozen=True, slots=True)
class _Resource:
    scenario: DeploymentSelection
    file: str
    ordinal: int
    kind: str
    namespace: str
    name: str
    body: dict[str, Any] = field(repr=False)


def _mapping(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
        raise ValueError("Kubernetes declaration must be a mapping with string keys")
    return value


def _name(value: Any) -> str:
    if not isinstance(value, str) or not value or "/" in value:
        raise ValueError("Kubernetes resource has invalid identity")
    return value


def _documents(value: Any, depth: int = 0) -> Iterator[dict[str, Any]]:
    if depth > 32:
        raise ValueError("Kubernetes List nesting exceeds supported depth")
    if value is None:
        return
    document = _mapping(value)
    if document.get("kind") != "List":
        yield document
        return
    items = document.get("items")
    if not isinstance(items, list):
        raise ValueError("Kubernetes List requires items")
    for item in items:
        yield from _documents(item, depth + 1)


def _configuration_data(
    resource: _Resource,
    index: dict[tuple[str, str, str, str], list[_Resource]],
    kind: str,
    name: str,
    limits: set[str],
    *,
    include_binary: bool = False,
) -> dict[str, str | None] | None:
    matches = index.get((resource.scenario.id, resource.namespace, kind, name), [])
    if len(matches) != 1:
        limits.add("configuration_missing" if not matches else "configuration_ambiguous")
        return None
    body = matches[0].body
    result: dict[str, str | None] = {}
    for key, value in _mapping(body.get("data")).items():
        if not isinstance(value, str):
            result[key] = None
            limits.add("configuration_value_unsupported")
        elif kind == "Secret":
            try:
                result[key] = base64.b64decode(value, validate=True).decode("utf-8")
            except (ValueError, UnicodeError, binascii.Error):
                result[key] = None
                limits.add("configuration_value_unsupported")
        else:
            result[key] = value
    if include_binary and kind == "ConfigMap":
        for key, value in _mapping(body.get("binaryData")).items():
            try:
                decoded = (
                    base64.b64decode(value, validate=True).decode("utf-8")
                    if isinstance(value, str)
                    else None
                )
            except (ValueError, UnicodeError, binascii.Error):
                decoded = None
            result[key] = decoded if key not in result else None
            if result[key] is None:
                limits.add("configuration_value_unsupported")
    if kind == "Secret":
        for key, value in _mapping(body.get("stringData")).items():
            result[key] = value if isinstance(value, str) else None
    return result


def _mounted_data(
    resource: _Resource,
    index: dict[tuple[str, str, str, str], list[_Resource]],
    kind: str,
    name: str,
) -> ConfigurationData:
    limits: set[str] = set()
    values = _configuration_data(resource, index, kind, name, limits, include_binary=True)
    matches = index.get((resource.scenario.id, resource.namespace, kind, name), [])
    return ConfigurationData(
        tuple(sorted(values.items())) if values is not None else None,
        matches[0].file if len(matches) == 1 else None,
        tuple(sorted(limits)),
    )


def _environment(
    resource: _Resource,
    container: dict[str, Any],
    index: dict[tuple[str, str, str, str], list[_Resource]],
    defaults: dict[str, str | None] | None = None,
) -> tuple[dict[str, str | None], set[str], tuple[str, ...]]:
    values = dict(defaults or {})
    unknown_prefixes: set[str] = set()
    limits: set[str] = set()

    def data(kind: str, reference: dict[str, Any]) -> dict[str, str | None] | None:
        return _configuration_data(resource, index, kind, _name(reference.get("name")), limits)

    imports = container.get("envFrom", [])
    if imports is None:
        imports = []
    if not isinstance(imports, list):
        raise ValueError("Kubernetes envFrom requires a list")
    for entry in imports:
        entry = _mapping(entry)
        selected = [
            (kind, entry[key])
            for key, kind in (("configMapRef", "ConfigMap"), ("secretRef", "Secret"))
            if key in entry
        ]
        prefix = entry.get("prefix", "")
        if len(selected) != 1 or not isinstance(prefix, str):
            limits.add("configuration_source_unsupported")
            unknown_prefixes.add("")
            values = dict.fromkeys(values)
            continue
        kind, reference = selected[0]
        imported = data(kind, _mapping(reference))
        if imported is None:
            unknown_prefixes.add(prefix)
            values = {
                key: None if key.startswith(prefix) else value for key, value in values.items()
            }
        else:
            values.update((prefix + key, value) for key, value in imported.items())
    entries = container.get("env", [])
    if entries is None:
        entries = []
    if not isinstance(entries, list):
        raise ValueError("Kubernetes env requires a list")
    for entry in entries:
        entry = _mapping(entry)
        name = _name(entry.get("name"))
        value = entry.get("value")
        if "value" in entry and "valueFrom" not in entry:
            values[name] = value if isinstance(value, str) and "$(" not in value else None
            if values[name] is None:
                limits.add("environment_expression_unsupported")
            continue
        reference = _mapping(entry.get("valueFrom"))
        selected = [
            (kind, reference[key])
            for key, kind in (("configMapKeyRef", "ConfigMap"), ("secretKeyRef", "Secret"))
            if key in reference
        ]
        values[name] = None
        if len(selected) != 1 or "value" in entry:
            limits.add("configuration_source_unsupported")
            continue
        kind, source = selected[0]
        source = _mapping(source)
        imported = data(kind, source)
        key = source.get("key")
        if imported is not None and isinstance(key, str) and key in imported:
            values[name] = imported[key]
        else:
            limits.add("configuration_missing")
    return values, limits, tuple(sorted(unknown_prefixes))


def read_kubernetes(
    target: Path, *, scenarios: tuple[DeploymentSelection, ...] | None = None
) -> KubernetesInventory:
    target = target.resolve()
    resources = []
    for scenario in deployment_selections(target) if scenarios is None else scenarios:
        if scenario.kind is not DeploymentKind.KUBERNETES:
            continue
        for source in scenario.inputs:
            path = contained(target, source.path)
            if (target / source.path).is_symlink():
                raise ValueError("Kubernetes input contains symbolic links")
            raw_bytes = path.read_bytes()
            if hashlib.sha256(raw_bytes).hexdigest() != source.sha256:
                raise ValueError("Kubernetes scenario input changed; rediscover deployment inputs")
            documents = yaml.load_all(raw_bytes.decode("utf-8"), Loader=BoundedYamlLoader)
            for ordinal, document in enumerate(d for raw in documents for d in _documents(raw)):
                metadata = _mapping(document.get("metadata"))
                resources.append(
                    _Resource(
                        scenario,
                        source.path,
                        ordinal,
                        _name(document.get("kind")),
                        _name(metadata.get("namespace", "default")),
                        _name(metadata.get("name")),
                        document,
                    )
                )
                if len(resources) > 4096:
                    raise ValueError("Kubernetes resource inventory exceeds supported size")
    records = tuple(resources)
    index: dict[tuple[str, str, str, str], list[_Resource]] = defaultdict(list)
    for resource in records:
        index[resource.scenario.id, resource.namespace, resource.kind, resource.name].append(
            resource
        )
    workloads = []
    recipes = None
    quarkus_bindings = None
    for resource in records:
        if resource.kind not in {"Pod", "Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob"}:
            continue
        spec = _mapping(resource.body.get("spec"))
        if resource.kind == "CronJob":
            spec = _mapping(_mapping(_mapping(spec.get("jobTemplate")).get("spec")).get("template"))
        elif resource.kind != "Pod":
            spec = _mapping(spec.get("template"))
        template = resource.body if resource.kind == "Pod" else spec
        pod = _mapping(template.get("spec"))
        labels = _mapping(_mapping(template.get("metadata")).get("labels"))
        if not all(isinstance(value, str) for value in labels.values()):
            raise ValueError("Kubernetes pod labels must be strings")
        containers = pod.get("containers", [])
        if containers is None:
            containers = []
        if not isinstance(containers, list):
            raise ValueError("Kubernetes containers must be a list")
        container_names = [_name(_mapping(c).get("name")) for c in containers]
        if len(container_names) != len(set(container_names)):
            raise ValueError("Duplicate Kubernetes container identity")
        for container in containers:
            container = _mapping(container)
            name = _name(container.get("name"))
            image = container.get("image")
            application = dockerfile = origin = None
            directory: str | None = None
            inputs = list(resource.scenario.inputs)
            defaults: dict[str, str | None] = {}
            binding_limits: set[str] = set()
            facts = None
            entrypoint = command = None
            if isinstance(image, str):
                if recipes is None:
                    recipes = image_recipes(target)
                matches = [r for r in recipes if r.image == image_key(image)]
                if quarkus_bindings is None:
                    quarkus_bindings = quarkus_images(target)
                declared = [
                    binding for binding in quarkus_bindings if binding.image == image_key(image)
                ]
                conflicting_owners = (
                    len({item.root for item in matches} | {item.root for item in declared}) > 1
                )
                if len(set(matches)) == 1 and not conflicting_owners:
                    recipe = matches[0]
                    application, dockerfile, origin = (
                        recipe.root,
                        recipe.dockerfile,
                        "declared_maven_image_recipe",
                    )
                    facts = read_dockerfile(
                        target,
                        target / dockerfile,
                        build_args=dict(recipe.build_args),
                        build_context=target / (recipe.build_context or recipe.root),
                    )
                    directory = facts.working_directory
                    entrypoint, command = facts.entrypoint, facts.command
                    defaults.update(facts.environment)
                    binding_limits.update(
                        limit for limit in facts.limits if limit != "dockerfile_startup"
                    )
                    for relative in (*recipe.inputs, dockerfile):
                        path = local_input(target, target / relative)
                        inputs.append(
                            ContextInput(relative, hashlib.sha256(path.read_bytes()).hexdigest())
                        )
                else:
                    owners = {binding.root for binding in declared} if not matches else set()
                    if len(owners) == 1 and not conflicting_owners:
                        application = next(iter(owners))
                        origin = "declared_quarkus_image"
                        binding_limits.add("image_startup_unverified")
                        for relative in sorted(
                            {item for binding in declared for item in binding.inputs}
                        ):
                            path = local_input(target, target / relative)
                            inputs.append(
                                ContextInput(
                                    relative, hashlib.sha256(path.read_bytes()).hexdigest()
                                )
                            )
                    else:
                        binding_limits.add(
                            "image_ownership_ambiguous"
                            if matches or owners
                            else "image_ownership_unknown"
                        )
            else:
                binding_limits.add("image_ownership_unknown")
            values, limits, unknown_prefixes = _environment(resource, container, index, defaults)
            if "image_startup_unverified" in binding_limits:
                unknown_prefixes = tuple(sorted({*unknown_prefixes, ""}))
            if "workingDir" in container:
                value = container["workingDir"]
                directory = (
                    literal_working_directory(value)
                    if isinstance(value, str) and value.startswith("/")
                    else None
                )
                if directory is None:
                    limits.add("working_directory_unresolved")
            ports, port_limits = container_ports(container.get("ports"))
            limits.update((*binding_limits, *port_limits))
            if (
                len(index[resource.scenario.id, resource.namespace, resource.kind, resource.name])
                > 1
            ):
                limits.add("workload_ambiguous")
            if len(containers) > 1:
                limits.add("multiple_containers")
            launch_override = bool(container.get("command") or container.get("args"))
            if container.get("command"):
                entrypoint = launch_tokens(container["command"])
            if container.get("args"):
                command = launch_tokens(container["args"])
            launch = java_launch(entrypoint, command, directory, required=launch_override)
            limits.update(launch.limits)
            if launch_override and launch.limits:
                limits.add("startup_override")
            if facts is not None:
                ownership = artifact_ownership(
                    target, facts.copies, launch.artifact, unresolved=bool(facts.artifact_limits)
                )
                limits.update((*facts.artifact_limits, *ownership.limits))
                for relative in ownership.inputs:
                    path = local_input(target, target / relative)
                    inputs.append(
                        ContextInput(relative, hashlib.sha256(path.read_bytes()).hexdigest())
                    )
                if (
                    ownership.root is not None
                    and ownership.root != application
                    or "artifact_ownership_ambiguous" in ownership.limits
                ):
                    application = origin = None
                    limits.add("image_ownership_ambiguous")
            mounts = configuration_mounts(
                pod.get("volumes"),
                container.get("volumeMounts"),
                partial(_mounted_data, resource, index),
            )
            limits.update(limit for mount in mounts for limit in mount.limits)
            workloads.append(
                KubernetesWorkload(
                    f"{resource.scenario.id}/{resource.namespace}/{resource.kind}/{resource.name}/{resource.file}:{resource.ordinal}/{name}",
                    resource.scenario.id,
                    resource.namespace,
                    resource.kind,
                    resource.name,
                    name,
                    resource.file,
                    image if isinstance(image, str) else None,
                    tuple(sorted(labels.items())),
                    tuple(sorted(values.items())),
                    tuple(dict.fromkeys(inputs)),
                    tuple(sorted(limits)),
                    application,
                    origin,
                    dockerfile,
                    ports,
                    mounts,
                    unknown_prefixes,
                    directory,
                    container_probes(container, resource.file),
                )
            )
    services = []
    for resource in records:
        if resource.kind != "Service":
            continue
        spec = _mapping(resource.body.get("spec"))
        selector = _mapping(spec.get("selector"))
        targets = tuple(
            w.id
            for w in workloads
            if w.scenario_id == resource.scenario.id
            and w.namespace == resource.namespace
            and selector
            and all(dict(w.labels).get(k) == v for k, v in selector.items())
        )
        service_limits: tuple[str, ...] = (
            ("external_service",)
            if spec.get("type") == "ExternalName"
            else ("selector_unresolved",)
            if not targets
            else ()
        )
        if spec.get("type") == "ExternalName":
            targets = ()
        if len(index[resource.scenario.id, resource.namespace, resource.kind, resource.name]) > 1:
            service_limits += ("service_ambiguous",)
        if any("workload_ambiguous" in w.limits for w in workloads if w.id in targets):
            service_limits += ("selector_ambiguous",)
        if spec.get("clusterIP") == "None":
            service_limits += ("headless_service",)
        port_bindings = service_ports(
            spec.get("ports"),
            tuple(w for w in workloads if w.id in targets),
            unavailable=spec.get("type") == "ExternalName" or spec.get("clusterIP") == "None",
        )
        if any(p.limits for p in port_bindings):
            service_limits += ("service_ports_partial",)
        services.append(
            KubernetesServiceBinding(
                resource.scenario.id,
                resource.namespace,
                resource.name,
                resource.file,
                targets,
                (
                    resource.name,
                    f"{resource.name}.{resource.namespace}",
                    f"{resource.name}.{resource.namespace}.svc",
                ),
                service_limits,
                port_bindings,
            )
        )
    return KubernetesInventory(
        tuple(workloads),
        tuple(services),
        ingress_routes(records, tuple(services), tuple(workloads)),
    )
