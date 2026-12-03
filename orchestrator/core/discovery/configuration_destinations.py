"""Bounded outbound configuration evidence; never infer application-call edges."""

import re
import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from urllib.parse import urlsplit

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.services import Service, ignored, owner
from orchestrator.core.yaml_input import BoundedYamlLoader


@dataclass(frozen=True, slots=True)
class DestinationEvidence:
    file: str
    line: int
    column: int
    value: str
    kind: str
    source: str | None = None


@dataclass(frozen=True, slots=True)
class DestinationExtraction:
    destinations: tuple[DestinationEvidence, ...] = ()
    coverage: tuple[CoverageIssue, ...] = ()


def literal_endpoint(value: str) -> str | None:
    if not re.match(r"^https?://[A-Za-z0-9_.-]+:[0-9]+(?:[/?#]|$)", value):
        return None
    try:
        url = urlsplit(value)
        return f"{url.scheme}://{url.hostname}:{url.port}" if url.port is not None else None
    except ValueError:
        return None


def _mapping(node: Node | None) -> dict[str, Node]:
    return (
        {k.value: v for k, v in node.value if isinstance(k, ScalarNode)}
        if isinstance(node, MappingNode)
        else {}
    )


def _scalar(node: Node | None, default: str = "") -> str:
    return (
        node.value
        if isinstance(node, ScalarNode) and node.tag == "tag:yaml.org,2002:str"
        else default
    )


def _sequence(node: Node | None) -> list[Node]:
    return node.value if isinstance(node, SequenceNode) else []


def configuration_destinations(
    files: Mapping[str, str], services: tuple[Service, ...]
) -> DestinationExtraction:
    destinations: list[DestinationEvidence] = []
    coverage: list[CoverageIssue] = []

    def gap(file: str, line: int, detail: str) -> None:
        coverage.append(CoverageIssue(CoverageReason.UNSUPPORTED, file, line, detail))

    def add(file: str, node: ScalarNode, kind: str) -> None:
        if literal_endpoint(node.value) is None:
            if node.value.startswith(("http://", "https://")):
                gap(
                    file,
                    node.start_mark.line + 1,
                    "Configuration HTTP destination has dynamic or unsupported authority/port.",
                )
            return
        source = owner(file, services)
        destinations.append(
            DestinationEvidence(
                file, node.start_mark.line + 1, node.start_mark.column + 1, node.value, kind, source
            )
        )
        if source is None:
            gap(
                file,
                node.start_mark.line + 1,
                "Configuration destination ownership is unresolved; auxiliary workload evidence is retained without a Java call edge.",
            )

    resources: list[tuple[str, dict[str, Node]]] = []
    for file, text in sorted(files.items()):
        path = PurePosixPath(file)
        if ignored(path.parts[:-1]):
            continue
        if path.suffix in {".yaml", ".yml"}:
            try:
                for document in yaml.compose_all(text, Loader=BoundedYamlLoader):
                    resource = _mapping(document)
                    if _scalar(resource.get("kind")) == "List":
                        resources.extend(
                            (file, _mapping(n)) for n in _sequence(resource.get("items"))
                        )
                    else:
                        resources.append((file, resource))
            except yaml.YAMLError:
                gap(file, 1, "Configuration destination YAML could not be parsed.")
        if path.suffix != ".conf":
            continue
        # Require a literal local COPY recipe, not an arbitrary documentation/config string.
        recipe = files.get(str(path.parent / "Dockerfile"), "")
        connected = False
        for line in recipe.splitlines():
            try:
                recipe_tokens = shlex.split(line, comments=True)
            except ValueError:
                continue
            if (
                len(recipe_tokens) >= 3
                and recipe_tokens[0].upper() == "COPY"
                and path.name in recipe_tokens[1:-1]
                and not any(token.startswith("--from") for token in recipe_tokens[1:-1])
            ):
                connected = True
        if not connected:
            if re.search(r"\bproxy_pass\b", text):
                gap(
                    file, 1, "Nginx routing configuration ownership/build connection is unresolved."
                )
            continue
        statement: list[tuple[str, int]] = []
        tokens = re.finditer(
            r'#[^\n]*|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|[^\s;{}#"\']+|[;{}]', text
        )
        for token in tokens:
            word = token[0]
            if word.startswith("#"):
                continue
            if word not in {";", "{", "}"}:
                statement.append((word, token.start()))
                continue
            if statement and statement[0][0] == "proxy_pass":
                offset = statement[0][1]
                number = text.count("\n", 0, offset) + 1
                proxy_value = (
                    statement[1][0].strip("\"'") if len(statement) == 2 and word == ";" else ""
                )
                if literal_endpoint(proxy_value) is None:
                    gap(file, number, "Nginx proxy_pass has a dynamic or unsupported destination.")
                else:
                    source = owner(file, services)
                    destinations.append(
                        DestinationEvidence(
                            file,
                            number,
                            offset - text.rfind("\n", 0, offset),
                            proxy_value,
                            "nginx-routing",
                            source,
                        )
                    )
                    if source is None:
                        gap(file, number, "Nginx routing destination ownership is unresolved.")
            statement = []
        if statement and statement[0][0] == "proxy_pass":
            gap(
                file,
                text.count("\n", 0, statement[0][1]) + 1,
                "Nginx proxy_pass declaration is incomplete.",
            )

    configmaps: dict[tuple[str, str, str], list[tuple[str, dict[str, Node]]]] = {}
    for file, resource in resources:
        if _scalar(resource.get("kind")) != "ConfigMap":
            continue
        metadata = _mapping(resource.get("metadata"))
        key = (
            str(PurePosixPath(file).parent),
            _scalar(metadata.get("namespace"), "default"),
            _scalar(metadata.get("name")),
        )
        configmaps.setdefault(key, []).append((file, _mapping(resource.get("data"))))

    for file, resource in resources:
        kind = _scalar(resource.get("kind"))
        if kind not in {
            "Pod",
            "Deployment",
            "StatefulSet",
            "DaemonSet",
            "ReplicaSet",
            "Job",
            "CronJob",
        }:
            continue
        metadata = _mapping(resource.get("metadata"))
        namespace = _scalar(metadata.get("namespace"), "default")
        spec = _mapping(resource.get("spec"))
        if kind == "CronJob":
            spec = _mapping(_mapping(spec.get("jobTemplate")).get("spec"))
        if kind != "Pod":
            spec = _mapping(_mapping(spec.get("template")).get("spec"))

        def configmap(
            reference: dict[str, Node], location: Node, file: str = file, namespace: str = namespace
        ) -> tuple[str, dict[str, Node]] | None:
            name = _scalar(reference.get("name"))
            matches = configmaps.get((str(PurePosixPath(file).parent), namespace, name), [])
            if len(matches) != 1:
                gap(
                    file,
                    location.start_mark.line + 1,
                    "Local ConfigMap environment reference is missing or ambiguous; alternatives are not merged.",
                )
                return None
            return matches[0]

        for container in (
            *_sequence(spec.get("containers")),
            *_sequence(spec.get("initContainers")),
        ):
            fields = _mapping(container)
            for entry in _sequence(fields.get("env")):
                env = _mapping(entry)
                value = env.get("value")
                if isinstance(value, ScalarNode):
                    add(file, value, "kubernetes-environment")
                reference = _mapping(_mapping(env.get("valueFrom")).get("configMapKeyRef"))
                if reference:
                    resolved = configmap(reference, entry)
                    if resolved:
                        source_file, data = resolved
                        value = data.get(_scalar(reference.get("key")))
                        if isinstance(value, ScalarNode):
                            add(source_file, value, "kubernetes-configmap-environment")
                        else:
                            gap(
                                file,
                                entry.start_mark.line + 1,
                                "Local ConfigMap environment key is unavailable.",
                            )
            for entry in _sequence(fields.get("envFrom")):
                reference = _mapping(_mapping(entry).get("configMapRef"))
                if reference:
                    resolved = configmap(reference, entry)
                    if resolved:
                        for value in resolved[1].values():
                            if isinstance(value, ScalarNode):
                                add(resolved[0], value, "kubernetes-configmap-environment")
    return DestinationExtraction(tuple(dict.fromkeys(destinations)), tuple(dict.fromkeys(coverage)))
