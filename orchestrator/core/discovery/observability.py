"""Bounded local logging and Prometheus declarations, without executing targets."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.compose import ComposeService, read_compose
from orchestrator.core.discovery.config import (
    CONFIG_NAMES,
    PROPERTY_ASSIGNMENT,
    configuration_documents,
    owned_configuration_paths,
    selected_properties,
)
from orchestrator.core.discovery.inventory import BuildModule
from orchestrator.core.discovery.property_resolution import ResolutionStatus
from orchestrator.core.discovery.services import Service
from orchestrator.core.evidence import EvidenceWitness


class ObservabilityKind(StrEnum):
    LOG_FILE = "spring-boot-1.5-log-file"
    PROMETHEUS = "prometheus-static-scrape"


@dataclass(frozen=True, slots=True)
class ObservabilityDeclaration:
    kind: ObservabilityKind
    service: str
    file: str
    line: int
    subject: str
    witnesses: tuple[EvidenceWitness, ...] = ()


@dataclass(frozen=True, slots=True)
class ObservabilityInventory:
    declarations: tuple[ObservabilityDeclaration, ...] = ()
    coverage: tuple[CoverageIssue, ...] = ()


def _mapping(node: Node | None) -> dict[str, Node]:
    if not isinstance(node, MappingNode):
        raise ValueError("Observability declaration requires a mapping")
    if any(
        not isinstance(key, ScalarNode) or key.tag != "tag:yaml.org,2002:str"
        for key, _ in node.value
    ):
        raise ValueError("Observability declaration has non-string keys")
    keys = [key.value for key, _ in node.value]
    if len(set(keys)) != len(keys):
        raise ValueError("Observability declaration has duplicate keys")
    return {key.value: value for key, value in node.value}


def _logging_lines(text: str, suffix: str, value: str) -> tuple[int, ...]:
    if suffix == ".properties":
        if any(line.rstrip().endswith("\\") for line in text.splitlines()):
            return ()
        return tuple(
            number
            for number, line in enumerate(text.splitlines(), 1)
            if (match := PROPERTY_ASSIGNMENT.fullmatch(line))
            and match[1] == "logging.file"
            and match[2] == value
        )
    if suffix not in {".yaml", ".yml"}:
        return ()
    try:
        documents = tuple(yaml.compose_all(text, Loader=yaml.SafeLoader))
        # Profile documents need selection and source-tier provenance.
        if len(documents) != 1:
            return ()
        top = _mapping(documents[0])
        logging = _mapping(top["logging"]) if "logging" in top else {}
        node = top.get("logging.file", logging.get("file"))
        if isinstance(node, ScalarNode) and node.value == value:
            return (node.start_mark.line + 1,)
    except (ValueError, yaml.YAMLError):
        pass
    return ()


def _logging(
    root: Path,
    files: Mapping[str, str],
    services: tuple[Service, ...],
    modules: tuple[BuildModule, ...],
    configuration: Mapping[str, Mapping[str, str]],
    cache: ExtractionCache,
) -> ObservabilityInventory:
    versions = {
        module.root: module.framework_version for module in modules if module.framework == "spring"
    }
    result: list[ObservabilityDeclaration] = []
    gaps: list[CoverageIssue] = []
    for service in services:
        version = versions.get(service.root)
        if not version or not re.fullmatch(r"1\.5\.[0-9]+\.RELEASE", version):
            continue
        paths = tuple(
            path.relative_to(root).as_posix()
            for path in owned_configuration_paths(root / service.root, CONFIG_NAMES)
        )
        value = configuration.get(service.root, {}).get("logging.file", "")
        if not value.strip() or any(token in value for token in ("${", "#{", "\0")):
            declared = False
            for path in paths:
                documents, _, _ = configuration_documents(files.get(path, ""), Path(path).suffix)
                declared |= any(document.get("logging.file", "").strip() for document in documents)
            if declared:
                gaps.append(
                    CoverageIssue(
                        CoverageReason.UNSUPPORTED,
                        service.root,
                        0,
                        "Local file logging declaration has unresolved effective configuration.",
                    )
                )
            continue
        context = cache.deployment_context
        selected = context.service_for(root / service.root) if context else None
        if selected:
            assert context is not None
            resolved = selected_properties(context, selected)
            property_fact = next((p for p in resolved.properties if p.key == "logging.file"), None)
            if (
                property_fact is None
                or property_fact.status is not ResolutionStatus.ESTABLISHED
                or property_fact.value != value
            ):
                gaps.append(
                    CoverageIssue(
                        CoverageReason.UNSUPPORTED,
                        service.root,
                        0,
                        "Selected file logging property is unresolved.",
                    )
                )
                continue
            paths = tuple(
                path for path in property_fact.origins if not path.startswith("environment:")
            )
        before = len(result)
        for file in paths:
            for line in _logging_lines(files.get(file, ""), Path(file).suffix, value):
                result.append(
                    ObservabilityDeclaration(
                        ObservabilityKind.LOG_FILE, service.name, file, line, "logging.file"
                    )
                )
        if len(result) == before:
            gaps.append(
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    service.root,
                    0,
                    "Effective file logging property has no supported local source location.",
                )
            )
    return ObservabilityInventory(tuple(result), tuple(gaps))


def _prometheus_configuration(
    files: Mapping[str, str], binding: ComposeService
) -> tuple[str, int] | None:
    if (
        not binding.root
        or not binding.dockerfile
        or binding.configuration_limits
        or binding.network_limits
        # The exact ADD recipe below establishes the configuration copy for this check.
        or any(limit != "dockerfile_copy_unresolved" for limit in binding.deployment_limits)
        or any(
            volume.target == "/etc/prometheus"
            or volume.target.startswith("/etc/prometheus/")
            or "/etc/prometheus".startswith(volume.target.rstrip("/") + "/")
            for volume in binding.volumes
        )
    ):
        return None
    instructions = [
        (line, text.strip())
        for line, text in enumerate(files.get(binding.dockerfile, "").splitlines(), 1)
        if text.strip() and not text.lstrip().startswith("#")
    ]
    if len(instructions) != 2 or not re.fullmatch(
        r"FROM\s+prom/prometheus:v2\.4\.2", instructions[0][1], re.I
    ):
        return None
    if not re.fullmatch(r"ADD\s+prometheus\.yml\s+/etc/prometheus/", instructions[1][1], re.I):
        return None
    file = str(Path(binding.root) / "prometheus.yml")
    return (file, instructions[1][0]) if file in files else None


def _scrapes(
    files: Mapping[str, str], bindings: tuple[ComposeService, ...], services: tuple[Service, ...]
) -> ObservabilityInventory:
    owners = {service.root: service.name for service in services}
    result = []
    gaps = []
    for binding in bindings:
        recipe = _prometheus_configuration(files, binding)
        if recipe is None:
            if re.search(
                r"(?m)^\s*FROM\s+prom/prometheus:v2\.4\.2(?:\s|$)",
                files.get(binding.dockerfile or "", ""),
            ):
                gaps.append(
                    CoverageIssue(
                        CoverageReason.UNSUPPORTED,
                        binding.dockerfile or binding.file,
                        1,
                        "Prometheus configuration binding or container override is unresolved.",
                    )
                )
            continue
        file, recipe_line = recipe
        local: list[ObservabilityDeclaration] = []
        try:
            if any(
                isinstance(token, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken))
                for token in yaml.scan(files[file])
            ):
                raise ValueError("Prometheus aliases or anchors are unsupported")
            top = _mapping(yaml.compose(files[file], Loader=yaml.SafeLoader))
            jobs = top.get("scrape_configs")
            if not isinstance(jobs, SequenceNode):
                raise ValueError("Prometheus scrape_configs must be a sequence")
            networks = {network.identity for network in binding.networks}
            for job in jobs.value:
                fields = _mapping(job)
                if set(fields) - {
                    "job_name",
                    "metrics_path",
                    "scrape_interval",
                    "scrape_timeout",
                    "scheme",
                    "static_configs",
                }:
                    raise ValueError("Prometheus job contains unsupported configuration")
                name_node = fields.get("job_name")
                if (
                    not isinstance(name_node, ScalarNode)
                    or name_node.tag != "tag:yaml.org,2002:str"
                    or not name_node.value
                ):
                    raise ValueError("Prometheus job name is unresolved")
                for name in ("metrics_path", "scheme"):
                    node = fields.get(name)
                    if node is not None and (
                        not isinstance(node, ScalarNode)
                        or "$" in node.value
                        or name == "scheme"
                        and node.value not in {"http", "https"}
                        or name == "metrics_path"
                        and not node.value.startswith("/")
                    ):
                        raise ValueError(
                            "Prometheus scrape transport or metrics path is unresolved"
                        )
                static = fields.get("static_configs")
                if not isinstance(static, SequenceNode):
                    raise ValueError("Prometheus static_configs must be a sequence")
                for entry in static.value:
                    options = _mapping(entry)
                    if set(options) - {"targets", "labels"}:
                        raise ValueError("Prometheus static config contains unsupported fields")
                    if "labels" in options and any(
                        not isinstance(value, ScalarNode) or value.tag != "tag:yaml.org,2002:str"
                        for value in _mapping(options["labels"]).values()
                    ):
                        raise ValueError("Prometheus static labels are unresolved")
                    targets = options.get("targets")
                    if not isinstance(targets, SequenceNode):
                        raise ValueError("Prometheus targets must be a sequence")
                    for target in targets.value:
                        if (
                            not isinstance(target, ScalarNode)
                            or target.tag != "tag:yaml.org,2002:str"
                        ):
                            raise ValueError("Prometheus target must be a literal string")
                        match = re.fullmatch(
                            r"([a-zA-Z0-9][a-zA-Z0-9_.-]*):([0-9]{1,5})", target.value
                        )
                        if not match or not 1 <= int(match[2]) <= 65535:
                            raise ValueError("Prometheus target address is unresolved")
                        if match[1] in {"localhost", "127.0.0.1"}:
                            continue
                        candidates = [
                            candidate
                            for candidate in bindings
                            if candidate.file == binding.file
                            and any(
                                network.identity in networks and match[1] in network.aliases
                                for network in candidate.networks
                            )
                        ]
                        if len(candidates) != 1:
                            gaps.append(
                                CoverageIssue(
                                    CoverageReason.AMBIGUOUS_SERVICE,
                                    file,
                                    target.start_mark.line + 1,
                                    "Prometheus static target has no unique local Compose service binding.",
                                )
                            )
                            continue
                        if candidates[0].name == binding.name:
                            continue
                        candidate = candidates[0]
                        if candidate.network_limits or candidate.root not in owners:
                            gaps.append(
                                CoverageIssue(
                                    CoverageReason.AMBIGUOUS_SERVICE,
                                    file,
                                    target.start_mark.line + 1,
                                    "Prometheus target application ownership is unresolved.",
                                )
                            )
                            continue
                        local.append(
                            ObservabilityDeclaration(
                                ObservabilityKind.PROMETHEUS,
                                owners[candidate.root],
                                file,
                                target.start_mark.line + 1,
                                target.value,
                                (
                                    EvidenceWitness(
                                        binding.dockerfile or binding.file,
                                        recipe_line,
                                        "Prometheus configuration ADD declaration",
                                    ),
                                    EvidenceWitness(
                                        binding.file, 1, "Local Compose assembly and service alias"
                                    ),
                                ),
                            )
                        )
            result.extend(local)
        except (ValueError, yaml.YAMLError):
            gaps.append(
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    file,
                    1,
                    "Prometheus scrape configuration is malformed or outside supported literal declarations.",
                )
            )
    return ObservabilityInventory(tuple(result), tuple(gaps))


def observability_declarations(
    root: Path,
    files: Mapping[str, str],
    services: tuple[Service, ...],
    modules: tuple[BuildModule, ...],
    configuration: Mapping[str, Mapping[str, str]],
    cache: ExtractionCache,
) -> ObservabilityInventory:
    root = root.resolve()
    logging = _logging(root, files, services, modules, configuration, cache)
    try:
        bindings = read_compose(root, cache=cache if cache.deployment_context else None).services
    except ValueError:
        if not any(
            re.search(r"(?mi)^\s*FROM\s+prom/prometheus:v2\.4\.2(?:\s|$)", text)
            for text in files.values()
        ):
            return logging
        return ObservabilityInventory(
            logging.declarations,
            (
                *logging.coverage,
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    ".",
                    0,
                    "Compose observability bindings are malformed or unresolved.",
                ),
            ),
        )
    scrapes = _scrapes(files, bindings, services)
    return ObservabilityInventory(
        (*logging.declarations, *scrapes.declarations), (*logging.coverage, *scrapes.coverage)
    )
