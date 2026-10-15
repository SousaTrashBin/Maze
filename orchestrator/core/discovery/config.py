"""Read default configuration without guessing active profiles or conflicting values."""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

from orchestrator.core.analysis.base_validator import TargetPath
from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.discovery.deployment import (
    DeploymentContext,
    ServiceContext,
    current_context,
)

CONFIG_NAMES = frozenset(
    {
        "application.properties",
        "application.yml",
        "application.yaml",
        "bootstrap.properties",
        "bootstrap.yml",
        "bootstrap.yaml",
    }
)
IGNORED_DIRECTORIES = frozenset(
    {
        "test",
        "tests",
        "target",
        "build",
        ".git",
        ".github",
        ".venv",
        "node_modules",
        "infra",
        "helm",
        "charts",
        "templates",
        "deploy",
        "deployment",
        "deployments",
        "workloads",
        "docs",
        "ci",
        "pipeline",
        "__pycache__",
    }
)
PROPERTY_ASSIGNMENT = re.compile(r"\s*([^:=\s]+)\s*[:=]\s*(.*)")
ABSENT_VALUE = "\0MAZE_ABSENT"


def environment_spellings(key: str, framework: str) -> set[str]:
    names = {re.sub(r"[^A-Za-z0-9]", "_", key).upper()}
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
        names.add(key)
    if framework == "spring":
        names.add(key.replace("-", "").replace(".", "_").upper())
        kebab = re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", key)
        names.add(re.sub(r"[^A-Za-z0-9]", "_", kebab).upper())
    if framework == "quarkus" and key.startswith("quarkus.rest-client."):
        alias, separator, suffix = key[len("quarkus.rest-client.") :].rpartition(".")
        if separator:
            names.add(
                re.sub(r"[^A-Za-z0-9]", "_", f'quarkus.rest-client."{alias}".{suffix}').upper()
            )
    return names


class _SelectedLoader(yaml.SafeLoader):
    """Reject duplicate YAML keys rather than turn a conflict into a known value."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        self.flatten_mapping(node)
        keys = [self.construct_object(key, deep=deep) for key, _ in node.value]
        if len(keys) != len(set(keys)):
            raise ValueError("Selected YAML mapping contains duplicate keys")
        return super().construct_mapping(node, deep=deep)


def _flatten(data: Any, prefix: str = "") -> Iterator[tuple[str, str]]:
    if not isinstance(data, dict):
        return
    for key, value in data.items():
        name = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            yield from _flatten(value, name)
        elif value is not None and not isinstance(value, list):
            yield name, str(value)


def _property_pairs(text: str) -> Iterator[tuple[str, str]]:
    for line in text.splitlines():
        if line.lstrip().startswith(("#", "!")):
            continue
        match = PROPERTY_ASSIGNMENT.match(line)
        if match:
            yield match[1], match[2]


def _yaml_pairs(text: str) -> Iterator[tuple[str, str]]:
    try:
        for document in yaml.safe_load_all(text):
            if document is not None and not isinstance(document, dict):
                raise ValueError("Runtime YAML configuration must be a mapping")
            entries = dict(_flatten(document))
            if (
                "spring.config.activate.on-profile" not in entries
                and "spring.profiles" not in entries
            ):
                yield from entries.items()
    except yaml.YAMLError as exc:
        raise ValueError("Malformed runtime YAML configuration") from exc


def read_config(directory: TargetPath, *, cache: ExtractionCache | None = None) -> dict[str, str]:
    directory = Path(directory).resolve()
    context = current_context(directory, cache=cache)
    selected = context.service_for(directory) if context else None
    if context is not None and selected is not None:
        return selected_config(context, selected)
    values: dict[str, set[str]] = {}
    for path in sorted(directory.rglob("*")):
        if any(part in IGNORED_DIRECTORIES for part in path.relative_to(directory).parts):
            continue
        if path.name not in CONFIG_NAMES:
            continue
        # Parent-level configuration must not absorb nested application modules.
        nested = path.parent
        markers = (
            "pom.xml",
            "build.gradle",
            "build.gradle.kts",
            "pyproject.toml",
            "package.json",
            "Dockerfile",
            "requirements.txt",
        )
        belongs_to_child = False
        while nested != directory:
            if any((nested / marker).is_file() for marker in markers):
                belongs_to_child = True
                break
            nested = nested.parent
        if belongs_to_child:
            continue
        if not path.resolve().is_relative_to(directory):
            raise ValueError("Runtime configuration escapes service directory")
        text = path.read_text(encoding="utf-8")
        pairs = _property_pairs(text) if path.suffix == ".properties" else _yaml_pairs(text)
        for key, value in pairs:
            values.setdefault(key, set()).add(value)
    return {key: next(iter(options)) for key, options in values.items() if len(options) == 1}


def selected_config(context: DeploymentContext, service: ServiceContext) -> dict[str, str]:
    """Resolve the supported local configuration tiers; retain uncertainty as expressions."""
    values: dict[str, tuple[int, set[str]]] = {}
    env_spellings: dict[str, set[str]] = {}
    unsupported = False
    for relative in service.config_files:
        path = context.target / relative
        profiled = path.stem == f"application-{service.profile}"
        if path.stem not in {"application", f"application-{service.profile}"}:
            raise ValueError(
                "Only application and selected-profile configuration files are supported"
            )
        if path.suffix == ".properties":
            if any(line.rstrip().endswith("\\") for line in path.read_text().splitlines()):
                unsupported = True
            documents = [dict(_property_pairs(path.read_text()))]
            # Preserve conflicting repeated assignments instead of guessing last-wins.
            pairs = list(_property_pairs(path.read_text()))
        elif path.suffix in {".yaml", ".yml"}:
            try:
                documents = []
                for document in yaml.load_all(path.read_text(), Loader=_SelectedLoader):
                    if document is not None and not isinstance(document, dict):
                        raise ValueError("Runtime YAML configuration must be a mapping")
                    documents.append(dict(_flatten(document)))
            except yaml.YAMLError as exc:
                raise ValueError("Malformed selected YAML configuration") from exc
            pairs = []
        else:
            raise ValueError("Unsupported selected configuration format")
        for document in documents:
            activation = document.get(
                "spring.config.activate.on-profile", document.get("spring.profiles")
            )
            if activation is not None:
                if not re.fullmatch(r"[\w-]+", activation):
                    unsupported = True
                    continue
                if activation != service.profile:
                    continue
            for key, value in pairs if path.suffix == ".properties" else document.items():
                tier = 30 if profiled else 20 if activation else 10
                if key.startswith("%"):
                    profile, separator, key = key[1:].partition(".")
                    if not separator or not re.fullmatch(r"[\w-]+", profile):
                        unsupported = True
                        continue
                    if profile != service.profile:
                        continue
                    tier = 30 if profiled else 20
                spelling = re.sub(r"[^A-Za-z0-9]", "_", key).upper()
                if service.framework == "quarkus":
                    key = key.replace('"', "")
                env_spellings.setdefault(key, set()).add(spelling)
                if key in {
                    "spring.config.import",
                    "spring.config.location",
                    "spring.config.additional-location",
                    "quarkus.config.locations",
                    "quarkus.config.profile.parent",
                }:
                    unsupported = True
                if (
                    key in {"spring.profiles.active", "quarkus.profile"}
                    and value != service.profile
                ):
                    unsupported = True
                previous = values.get(key)
                if previous is None or tier > previous[0]:
                    values[key] = (tier, {value})
                elif tier == previous[0]:
                    previous[1].add(value)
    config = {
        key: next(iter(options)) if len(options) == 1 else "${MAZE_CONFLICT}"
        for key, (_, options) in values.items()
    }
    environment = dict(service.environment)
    used_environment: set[str] = set()
    for key in tuple(config):
        # Only unambiguous env spellings of existing keys are supported; do not
        # invent relaxed-binding keys or interpret remote/secret config sources.
        spellings = env_spellings[key] | environment_spellings(key, service.framework)
        candidates = {env_value for n in spellings if (env_value := environment.get(n)) is not None}
        if candidates:
            used_environment.update(n for n in spellings if environment.get(n) is not None)
            config[key] = next(iter(candidates)) if len(candidates) == 1 else "${MAZE_CONFLICT}"
    if any(
        value is not None
        and (
            key
            in {
                "QUARKUS_CONFIG_LOCATIONS",
                "QUARKUS_CONFIG_PROFILE_PARENT",
                "SPRING_CONFIG_IMPORT",
                "SPRING_CONFIG_LOCATION",
                "SPRING_CONFIG_ADDITIONAL_LOCATION",
            }
            or key.startswith("QUARKUS_REST_CLIENT_")
            and key not in used_environment
        )
        for key, value in environment.items()
    ):
        unsupported = True
    for key, selected_value in environment.items():
        if selected_value is not None:
            config[key] = selected_value
        elif key not in config:
            config[key] = ABSENT_VALUE
    config["maze.selected-context"] = "true"
    if unsupported:
        config["maze.unsupported-config"] = "true"
    return config
