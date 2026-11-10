"""Recognize source-declared local probes during ingestion."""

import re
from pathlib import Path

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from orchestrator.core.discovery.compose import COMPOSE_NAMES


def local_probe_lines(relative_path: str, content: str) -> frozenset[int]:
    """Exclude only recognized local probes; unknown YAML retains every finding."""
    path = Path(relative_path)
    if path.suffix not in {".yaml", ".yml"}:
        return frozenset()
    try:
        root = yaml.compose(content, Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        return frozenset()

    def field(node: Node | None, name: str) -> Node | None:
        return (
            next((v for k, v in node.value if k.value == name), None)
            if isinstance(node, MappingNode)
            else None
        )

    def scalars(node: Node | None) -> list[ScalarNode]:
        if isinstance(node, ScalarNode):
            return [node]
        if isinstance(node, SequenceNode):
            return [s for child in node.value for s in scalars(child)]
        return []

    candidates: list[Node | None] = []
    if path.name in COMPOSE_NAMES:
        services = field(root, "services")
        if isinstance(services, MappingNode):
            candidates.extend(field(field(v, "healthcheck"), "test") for _, v in services.value)
    jobs = field(root, "scrape_configs")
    if isinstance(jobs, SequenceNode):
        for job in jobs.value:
            name = field(job, "job_name")
            configurations = field(job, "static_configs")
            if (
                isinstance(name, ScalarNode)
                and name.value == "prometheus"
                and isinstance(configurations, SequenceNode)
            ):
                candidates.extend(
                    field(configuration, "targets") for configuration in configurations.value
                )
    lines: set[int] = set()
    for candidate in candidates:
        values = scalars(candidate)
        endpoints = [
            m
            for scalar in values
            for m in re.findall(r"localhost|\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}\b", scalar.value)
        ]
        if endpoints and all(v == "localhost" or v.startswith("127.") for v in endpoints):
            for scalar in values:
                lines.update(
                    range(
                        scalar.start_mark.line + 1,
                        scalar.end_mark.line + 1 + int(scalar.end_mark.column > 0),
                    )
                )
    return frozenset(lines)


def container_image_lines(relative_path: str, content: str) -> frozenset[int]:
    """Ignore only container image scalars; keep endpoint siblings on flow-mapping lines."""
    if Path(relative_path).suffix not in {".yaml", ".yml"}:
        return frozenset()
    try:
        documents = tuple(yaml.compose_all(content, Loader=yaml.SafeLoader))
    except yaml.YAMLError:
        return frozenset()

    def field(node: Node | None, name: str) -> Node | None:
        return (
            next((v for k, v in node.value if isinstance(k, ScalarNode) and k.value == name), None)
            if isinstance(node, MappingNode)
            else None
        )

    images: list[ScalarNode] = []
    for document in documents:
        services = field(document, "services")
        if isinstance(services, MappingNode):
            for _, service in services.value:
                image = field(service, "image")
                if isinstance(image, ScalarNode):
                    images.append(image)
        kind = field(document, "kind")
        api = field(document, "apiVersion")
        if not isinstance(kind, ScalarNode) or not isinstance(api, ScalarNode):
            continue
        paths = {
            "Pod": ("spec",),
            "Deployment": ("spec", "template", "spec"),
            "StatefulSet": ("spec", "template", "spec"),
            "DaemonSet": ("spec", "template", "spec"),
            "ReplicaSet": ("spec", "template", "spec"),
            "ReplicationController": ("spec", "template", "spec"),
            "Job": ("spec", "template", "spec"),
            "CronJob": ("spec", "jobTemplate", "spec", "template", "spec"),
        }
        pod = document
        for name in paths.get(kind.value, ()):
            pod = field(pod, name)
        if kind.value not in paths:
            continue
        for name in ("containers", "initContainers", "ephemeralContainers"):
            containers = field(pod, name)
            if isinstance(containers, SequenceNode):
                for container in containers.value:
                    image = field(container, "image")
                    if isinstance(image, ScalarNode):
                        images.append(image)
    masked = list(content)
    candidates: set[int] = set()
    for image in images:
        for index in range(image.start_mark.index, image.end_mark.index):
            if masked[index] not in "\r\n":
                masked[index] = " "
        candidates.update(range(image.start_mark.line + 1, image.end_mark.line + 2))
    remaining = "".join(masked).splitlines()
    return frozenset(
        line
        for line in candidates
        if line <= len(remaining)
        and not re.search(r"localhost|\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}\b", remaining[line - 1])
    )
