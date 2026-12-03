"""Read default configuration without guessing active profiles or conflicting values."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

import yaml

from orchestrator.core.analysis.base_validator import TargetPath
from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.discovery.deployment import (
    DeploymentContext,
    ServiceContext,
    current_context,
)
from orchestrator.core.discovery.property_resolution import ResolvedConfiguration
from orchestrator.core.yaml_input import BoundedYamlLoader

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
        ".maze-preparation",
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


class _SelectedLoader(BoundedYamlLoader):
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
        elif isinstance(value, list) and (
            name in {"spring.config.import", "spring.profiles.active", "spring.profiles.include"}
            or name.startswith("spring.profiles.group.")
        ):
            yield (
                name,
                ",".join(value)
                if all(isinstance(item, str) for item in value)
                else "${MAZE_UNSUPPORTED_CONFIG}",
            )
        elif value is not None and not isinstance(value, list):
            yield name, str(value)
        elif isinstance(value, list) and name.startswith(
            (
                "spring.cloud.gateway.routes",
                "spring.cloud.gateway.default-filters",
                "spring.cloud.gateway.server.webflux.routes",
                "spring.cloud.gateway.server.webflux.default-filters",
            )
        ):
            if len(value) > 128:
                raise ValueError("Gateway configuration list exceeds supported size")
            for index, item in enumerate(value):
                indexed = f"{name}[{index}]"
                if isinstance(item, dict):
                    yield from _flatten(item, indexed)
                else:
                    yield (
                        indexed,
                        str(item)
                        if isinstance(item, (str, int, bool))
                        else "${MAZE_UNSUPPORTED_CONFIG}",
                    )


def _property_pairs(text: str) -> Iterator[tuple[str, str]]:
    for line in text.splitlines():
        if line.lstrip().startswith(("#", "!")):
            continue
        match = PROPERTY_ASSIGNMENT.match(line)
        if match:
            yield match[1], match[2]


def _yaml_pairs(text: str) -> Iterator[tuple[str, str]]:
    try:
        for document in yaml.load_all(text, Loader=BoundedYamlLoader):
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
    if cache is None or cache.configurations is None or not directory.is_relative_to(cache.target):
        return _read_config(directory, context)
    key = (directory.relative_to(cache.target).as_posix(), context)
    if key not in cache.configurations:
        cache.configurations[key] = MappingProxyType(_read_config(directory, context))
    return dict(cache.configurations[key])


def _read_config(directory: Path, context: DeploymentContext | None) -> dict[str, str]:
    selected = context.service_for(directory) if context else None
    if context is not None and selected is not None:
        return selected_config(context, selected)
    values: dict[str, set[str]] = {}
    for path in owned_configuration_paths(directory, CONFIG_NAMES):
        text = path.read_text(encoding="utf-8")
        pairs = _property_pairs(text) if path.suffix == ".properties" else _yaml_pairs(text)
        for key, value in pairs:
            values.setdefault(key, set()).add(value)
    return {key: next(iter(options)) for key, options in values.items() if len(options) == 1}


def owned_configuration_paths(directory: Path, names: frozenset[str]) -> tuple[Path, ...]:
    paths = []
    for path in sorted(directory.rglob("*")):
        if any(part in IGNORED_DIRECTORIES for part in path.relative_to(directory).parts):
            continue
        if path.name not in names or not path.is_file():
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
        paths.append(path)
    return tuple(paths)


def _selected_documents(
    path: Path,
) -> tuple[list[dict[str, str]], list[tuple[str, str]], bool]:
    """Keep selected-format parsing separate from profile and tier selection."""
    if path.stat().st_size > 1048576:
        raise ValueError("Selected configuration exceeds supported size")
    text = path.read_text(encoding="utf-8")
    if path.suffix in {".yaml", ".yml"} and any(
        isinstance(token, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken))
        for token in yaml.scan(text)
    ):
        return [], [], True
    return configuration_documents(text, path.suffix)


def configuration_documents(
    text: str,
    suffix: str,
) -> tuple[list[dict[str, str]], list[tuple[str, str]], bool]:
    """Parse configuration text without materializing mounted/private inputs on disk."""
    unsupported = False
    if suffix == ".properties":
        if any(line.rstrip().endswith("\\") for line in text.splitlines()):
            unsupported = True
        documents = [dict(_property_pairs(text))]
        # Preserve conflicting repeated assignments instead of guessing last-wins.
        pairs = list(_property_pairs(text))
    elif suffix in {".yaml", ".yml"}:
        try:
            documents = []
            for document in yaml.load_all(text, Loader=_SelectedLoader):
                if document is not None and not isinstance(document, dict):
                    raise ValueError("Runtime YAML configuration must be a mapping")
                documents.append(dict(_flatten(document)))
        except yaml.YAMLError as exc:
            raise ValueError("Malformed selected YAML configuration") from exc
        pairs = []
    else:
        raise ValueError("Unsupported selected configuration format")
    return documents, pairs, unsupported


@dataclass(frozen=True, slots=True)
class ConfigurationSource:
    path: str
    priority: tuple[int, ...] = ()
    minimum_tier: int = 10


def selected_sources(
    root: Path, service: ServiceContext
) -> tuple[tuple[ConfigurationSource, ...], bool]:
    """Resolve literal, source-local Spring imports without reading remote configuration."""
    from orchestrator.core.discovery.deployment import _local

    sources: list[ConfigurationSource] = []
    seen: set[str] = set()
    unsupported = False
    bootstrap: dict[str, str] = {}
    for relative in service.config_files:
        documents, _, _ = _selected_documents(root / relative)
        for document in documents:
            if (
                document.get("spring.config.activate.on-profile", service.profile)
                == service.profile
            ):
                bootstrap.update(document)
    environment = dict(service.environment)
    for key, name in (
        ("spring.application.name", "SPRING_APPLICATION_NAME"),
        ("spring.cloud.config.name", "SPRING_CLOUD_CONFIG_NAME"),
        ("spring.cloud.config.label", "SPRING_CLOUD_CONFIG_LABEL"),
        ("spring.cloud.config.uri", "SPRING_CLOUD_CONFIG_URI"),
        ("spring.cloud.config.profile", "SPRING_CLOUD_CONFIG_PROFILE"),
        ("spring.cloud.config.enabled", "SPRING_CLOUD_CONFIG_ENABLED"),
        ("spring.cloud.config.discovery.enabled", "SPRING_CLOUD_CONFIG_DISCOVERY_ENABLED"),
    ):
        if environment.get(name) is not None:
            bootstrap[key] = environment[name] or ""
    from orchestrator.core.discovery.property_resolution import resolve_properties

    bootstrap = resolve_properties(
        bootstrap
        | {key: value if value is not None else ABSENT_VALUE for key, value in environment.items()},
        missing_is_absent=False,
    ).mapping()

    def visit(relative: str, priority: tuple[int, ...], tier: int, chain: tuple[str, ...]) -> None:
        nonlocal unsupported
        if relative in chain or len(chain) >= 32 or len(seen) >= 128:
            unsupported = True
            return
        if relative in seen:
            return
        try:
            path = _local(root, relative)
        except ValueError:
            unsupported = True
            return
        if not path.is_relative_to(root):
            unsupported = True
            return
        seen.add(relative)
        sources.append(ConfigurationSource(relative, priority, tier))
        documents, pairs, limited = _selected_documents(path)
        unsupported |= limited
        if service.framework != "spring":
            return
        imports = {value for key, value in pairs if key == "spring.config.import"}
        if len(imports) > 1:
            unsupported = True
            return
        import_index = 0
        for document in documents:
            activation = document.get(
                "spring.config.activate.on-profile", document.get("spring.profiles")
            )
            if activation is not None and activation != service.profile:
                continue
            parent_tier = max(tier, 20 if activation else 10)
            for entry in document.get("spring.config.import", "").split(","):
                if not entry:
                    continue
                entry = entry.strip()
                optional = entry.startswith("optional:")
                if optional:
                    entry = entry.removeprefix("optional:")
                if entry.startswith("configserver:"):
                    enabled = bootstrap.get("spring.cloud.config.enabled", "true")
                    if enabled == "false":
                        continue
                    if (
                        enabled != "true"
                        or bootstrap.get("spring.cloud.config.discovery.enabled", "false")
                        != "false"
                        or bootstrap.get("spring.cloud.config.profile", service.profile)
                        != service.profile
                    ):
                        unsupported = True
                        continue
                    unsupported = True
                    continue
                if entry.startswith("classpath:"):
                    base = root / service.root / "src/main/resources"
                    entry = entry.removeprefix("classpath:").lstrip("/")
                elif entry.startswith("file:"):
                    base = root / service.root
                    entry = entry.removeprefix("file:")
                else:
                    base = path.parent
                if (
                    not entry
                    or any(c in entry for c in ("$", "*", "?", ":", "\\"))
                    or Path(entry).is_absolute()
                    or ".." in Path(entry).parts
                ):
                    unsupported = True
                    continue
                imported = base / entry
                if not imported.is_file():
                    unsupported |= not optional
                    continue
                import_index += 1
                order = (*priority, import_index)
                imported_relative = imported.relative_to(root).as_posix()
                visit(imported_relative, (*order, 0), parent_tier, (*chain, relative))
                profiled = imported.with_stem(imported.stem + "-" + service.profile)
                if profiled.is_file():
                    visit(
                        profiled.relative_to(root).as_posix(),
                        (*order, 1),
                        max(parent_tier, 30),
                        (*chain, relative),
                    )

    for relative in service.config_files:
        path = root / relative
        if path.stem not in {"application", f"application-{service.profile}"}:
            raise ValueError(
                "Only application and selected-profile configuration files are supported"
            )
        visit(relative, (), 30 if path.stem != "application" else 10, ())
    return tuple(sources), unsupported


def _apply_selected_environment(
    config: dict[str, str], env_spellings: dict[str, set[str]], service: ServiceContext
) -> bool:
    """Apply only reviewed environment inputs and report unsupported sources."""
    unsupported = False
    environment = dict(service.environment)
    used_environment: set[str] = set()
    for key in tuple(config):
        # Accept only unambiguous aliases for known keys. Remote and secret values stay unresolved.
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
    return unsupported


def selected_properties(
    context: DeploymentContext, service: ServiceContext
) -> ResolvedConfiguration:
    """Resolve the supported local configuration tiers; retain uncertainty as expressions."""
    values: dict[str, tuple[tuple[int, tuple[int, ...]], set[str]]] = {}
    env_spellings: dict[str, set[str]] = {}
    property_origins: dict[str, set[str]] = {}
    sources, unsupported = selected_sources(context.target, service)
    for source in sources:
        path = context.target / source.path
        profiled = path.stem == f"application-{service.profile}"
        documents, pairs, file_unsupported = _selected_documents(path)
        if file_unsupported:
            unsupported = True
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
                tier = max(source.minimum_tier, 30 if profiled else 20 if activation else 10)
                if key.startswith("%"):
                    profile, separator, key = key[1:].partition(".")
                    if not separator or not re.fullmatch(r"[\w-]+", profile):
                        unsupported = True
                        continue
                    if profile != service.profile:
                        continue
                    tier = max(source.minimum_tier, 30 if profiled else 20)
                spelling = re.sub(r"[^A-Za-z0-9]", "_", key).upper()
                if service.framework == "quarkus":
                    key = key.replace('"', "")
                env_spellings.setdefault(key, set()).add(spelling)
                if (
                    key
                    in {
                        "spring.config.location",
                        "spring.config.name",
                        "spring.config.additional-location",
                        "spring.profiles.include",
                        "quarkus.config.locations",
                        "quarkus.config.profile.parent",
                    }
                    or key.startswith("spring.profiles.group.")
                    or key == "spring.config.import"
                    and service.framework != "spring"
                ):
                    unsupported = True
                priority = (tier, source.priority)
                previous = values.get(key)
                if previous is None or priority > previous[0]:
                    values[key] = (priority, {value})
                    property_origins[key] = {source.path}
                elif priority == previous[0]:
                    previous[1].add(value)
                    property_origins[key].add(source.path)
    config = {
        key: next(iter(options)) if len(options) == 1 else "${MAZE_CONFLICT}"
        for key, (_, options) in values.items()
    }
    if _apply_selected_environment(config, env_spellings, service):
        unsupported = True
    if any(
        config.get(key, service.profile) != service.profile
        for key in ("spring.profiles.active", "quarkus.profile")
    ):
        unsupported = True
    from orchestrator.core.discovery.property_resolution import resolve_properties

    environment = dict(service.environment)
    opaque_runtime = any(
        environment.get(key) is not None
        for key in {
            "JAVA_TOOL_OPTIONS",
            "JDK_JAVA_OPTIONS",
            "JAVA_OPTS",
            "JAVA_OPTIONS",
            "SPRING_APPLICATION_JSON",
        }
    )
    unsupported |= opaque_runtime
    known_environment = {
        key
        for key in config
        if not opaque_runtime and (service.framework == "spring" or not unsupported)
        if any(
            name in dict(service.environment) and dict(service.environment)[name] is not None
            for name in environment_spellings(key, service.framework)
        )
    }
    private: dict[str, str | None] = {
        key: value if not unsupported or key in known_environment else None
        for key, value in config.items()
    }
    origins = {
        key: tuple(
            sorted(
                "environment:" + name
                for name in environment_spellings(key, service.framework)
                if environment.get(name) is not None
            )
        )
        if key in known_environment
        else tuple(sorted(property_origins.get(key, set())))
        for key in private
    }
    return resolve_properties(
        private, unknown_sources=unsupported, missing_is_absent=False, origins=origins
    )


def selected_config(context: DeploymentContext, service: ServiceContext) -> dict[str, str]:
    result = selected_properties(context, service)
    config = result.mapping()
    # The legacy notice remains readable; consumers use property-local states.
    unsupported = result.unknown_sources
    if unsupported:
        config["maze.unsupported-config"] = "true"
    return config
