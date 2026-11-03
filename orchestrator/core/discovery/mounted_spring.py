"""Bounded source-declared Spring mounted configuration, without app startup or file writes."""

import hashlib
import re
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import yaml

from orchestrator.core.discovery.config import (
    configuration_documents,
    environment_spellings,
    selected_config,
    selected_sources,
)
from orchestrator.core.discovery.default_configuration import default_configuration_locations
from orchestrator.core.discovery.deployment import ContextInput, DeploymentContext, ServiceContext
from orchestrator.core.discovery.mounted_configuration import MountedConfiguration
from orchestrator.core.discovery.resolution import expand
from orchestrator.core.source import contained

if TYPE_CHECKING:
    from orchestrator.core.discovery.kubernetes import KubernetesWorkload


def mounted_spring_configuration(
    target: Path, workload: "KubernetesWorkload", *, profile: str
) -> MountedConfiguration:
    """Resolve bounded local/mounted locations under a selected single-profile context."""
    target = target.resolve()
    environment = dict(workload.environment)
    values: dict[str, str | None] = {}
    limits: set[str] = set()
    sources: list[str] = []
    inputs = list(workload.inputs)

    def obscure(reason: str) -> None:
        limits.add(reason)
        values.update(dict.fromkeys(values))

    replacement = environment.get("SPRING_CONFIG_LOCATION")
    additional = environment.get("SPRING_CONFIG_ADDITIONAL_LOCATION")
    if not re.fullmatch(r"[\w-]+", profile):
        return MountedConfiguration(
            workload.id,
            profile,
            (),
            (),
            tuple(inputs),
            ("profile_selection_unsupported",),
            "spring",
        )
    if replacement is None:
        if workload.application is None:
            limits.add("classpath_ownership_unresolved")
        else:
            root = workload.application
            config_files = tuple(
                p.relative_to(target).as_posix()
                for folder in ("", "config")
                for name in (
                    "application.properties",
                    "application.yaml",
                    "application.yml",
                    f"application-{profile}.properties",
                    f"application-{profile}.yaml",
                    f"application-{profile}.yml",
                )
                for p in (target / root / "src/main/resources" / folder / name,)
                if p.is_file()
            )
            service = ServiceContext(root, "spring", profile, config_files, ())
            context = DeploymentContext(target, "mounted-source-context", "", (), (service,), ())
            source_config = selected_config(context, service)
            values.update((k, v) for k, v in source_config.items() if not k.startswith("maze."))
            for source in selected_sources(target, service)[0]:
                source_path = contained(target, source.path)
                inputs.append(
                    ContextInput(source.path, hashlib.sha256(source_path.read_bytes()).hexdigest())
                )
            if "maze.unsupported-config" in source_config:
                obscure("classpath_configuration_unsupported")
        if "SPRING_CONFIG_LOCATION" in environment:
            obscure("mounted_location_unresolved")

    locations: list[str | None] = []
    for key, value in (
        ("SPRING_CONFIG_LOCATION", replacement),
        ("SPRING_CONFIG_ADDITIONAL_LOCATION", additional),
    ):
        if value is None:
            if key in environment:
                locations.append(None)
            continue
        locations.extend(value.split(","))
    if not locations and "SPRING_CONFIG_LOCATION" in environment:
        limits.add("mounted_locations_unselected")

    visited: set[str] = set()

    def covered(path: str) -> bool:
        return any(
            m.covered_directory is not None
            and not m.limits
            and path.startswith(m.covered_directory.rstrip("/") + "/")
            for m in workload.mounts
        ) and not any(
            m.key is None
            and m.covered_directory is None
            and (path == m.path or path.startswith(m.path.rstrip("/") + "/"))
            for m in workload.mounts
        )

    def consume_imports(value: str, parent: str, chain: tuple[str, ...]) -> None:
        for location in value.split(","):
            optional = location.strip().startswith("optional:")
            location = location.strip().removeprefix("optional:")
            uri = urlsplit(location)
            if (
                uri.scheme not in {"", "file"}
                or uri.netloc
                or uri.query
                or uri.fragment
                or any(c in location for c in "$*;%\\")
                or ".." in uri.path.split("/")
            ):
                obscure("mounted_import_unsupported")
                continue
            path = str(PurePosixPath(parent).parent / uri.path)
            if optional and not any(m.path == path for m in workload.mounts) and covered(path):
                continue
            consume(path, chain)
            candidate = PurePosixPath(path)
            variant = str(candidate.with_name(candidate.stem + "-" + profile + candidate.suffix))
            if any(m.path == variant and m.key is not None for m in workload.mounts):
                consume(variant, chain)
            elif not covered(variant):
                obscure("mounted_profile_variant_unresolved")

    def consume(path: str, chain: tuple[str, ...] = ()) -> None:
        if path in chain or len(chain) >= 32 or len(visited) >= 128:
            obscure("mounted_import_cycle_or_limit")
            return
        if path in visited:
            return
        visited.add(path)
        matches = [m for m in workload.mounts if m.path == path and m.key is not None]
        if len(matches) != 1 or matches[0].content is None or matches[0].limits:
            obscure("mounted_location_unresolved")
            return
        mount = matches[0]
        text = mount.content
        assert text is not None
        suffix = PurePosixPath(path).suffix
        if len(text) > 1048576 or suffix not in {".properties", ".yaml", ".yml"}:
            obscure("mounted_format_unsupported")
            return
        try:
            if suffix != ".properties" and any(
                isinstance(t, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken))
                for t in yaml.scan(text)
            ):
                obscure("mounted_yaml_alias_unsupported")
                return
            documents, pairs, unsupported = configuration_documents(text, suffix)
        except (ValueError, yaml.YAMLError, RecursionError):
            obscure("mounted_configuration_invalid")
            return
        if unsupported:
            obscure("mounted_configuration_unsupported")
            return
        sources.append(path)
        unknown_activation = False
        for number, document in enumerate(documents):
            layer: dict[str, str | None] = {}
            priorities: dict[str, int] = {}
            active = document.get(
                "spring.config.activate.on-profile", document.get("spring.profiles")
            )
            if active is not None and active != profile:
                if not re.fullmatch(r"[\w-]+", active):
                    unknown_activation = True
                continue
            priority = number + 1
            for key, value in pairs if suffix == ".properties" else document.items():
                if priority < priorities.get(key, 0):
                    continue
                if priority == priorities.get(key) and layer[key] != value:
                    layer[key] = None
                    limits.add("mounted_property_conflict")
                else:
                    layer[key] = value
                priorities[key] = priority
            values.update(layer)
            imports = document.get("spring.config.import")
            if imports:
                consume_imports(imports, path, (*chain, path))
            if any(
                k
                in {
                    "spring.config.location",
                    "spring.config.additional-location",
                    "spring.config.name",
                    "spring.profiles.include",
                }
                or k.startswith("spring.profiles.group.")
                for k in layer
            ):
                obscure("mounted_configuration_composition_unsupported")
        if unknown_activation:
            obscure("profile_activation_unsupported")

    if "SPRING_CONFIG_LOCATION" not in environment:
        discovered = default_configuration_locations(workload, "spring", profile)
        limits.update(discovered.limits)
        for default_file in discovered.files:
            consume(default_file)
        if not discovered.complete:
            obscure("default_locations_unresolved")

    for location in locations:
        if location is None:
            obscure("mounted_location_unresolved")
            continue
        location = location.strip().removeprefix("optional:")
        if not location.startswith("file:/") or any(
            s in location for s in ("$", "*", ";", "%", "\\")
        ):
            obscure("mounted_location_unsupported")
            continue
        parsed_location = urlsplit(location)
        if parsed_location.netloc or parsed_location.query or parsed_location.fragment:
            obscure("mounted_location_unsupported")
            continue
        path = parsed_location.path
        if ".." in path.split("/"):
            obscure("mounted_location_unsupported")
            continue
        if path.endswith("/"):
            candidates = [path + "application" + ext for ext in (".properties", ".yaml", ".yml")]
        else:
            candidates = [path]
        present = [
            p for p in candidates if any(m.path == p and m.key is not None for m in workload.mounts)
        ]
        if len(present) != 1:
            obscure("mounted_location_unresolved" if not present else "mounted_format_ambiguous")
            continue
        consume(present[0])
        runtime_file = PurePosixPath(present[0])
        variant = str(
            runtime_file.with_name(runtime_file.stem + "-" + profile + runtime_file.suffix)
        )
        if any(m.path == variant and m.key is not None for m in workload.mounts):
            consume(variant)
        elif not (
            any(
                m.covered_directory is not None
                and not m.limits
                and variant.startswith(m.covered_directory.rstrip("/") + "/")
                for m in workload.mounts
            )
            and not any(
                m.covered_directory is None
                and m.key is None
                and (variant == m.path or variant.startswith(m.path.rstrip("/") + "/"))
                for m in workload.mounts
            )
        ):
            obscure("mounted_profile_variant_unresolved")

    if any(key in environment for key in ("SPRING_CONFIG_NAME", "SPRING_PROFILES_INCLUDE")) or any(
        key.startswith("SPRING_PROFILES_GROUP_") for key in environment
    ):
        obscure("mounted_configuration_composition_unsupported")
    if "SPRING_CONFIG_IMPORT" in environment:
        imported = environment["SPRING_CONFIG_IMPORT"]
        if imported is None:
            obscure("mounted_import_unsupported")
        else:
            consume_imports(imported, "/application.properties", ())
    profile_value = environment.get(
        "SPRING_PROFILES_ACTIVE", values.get("spring.profiles.active", profile)
    )
    if profile_value != profile or not re.fullmatch(r"[\w-]+", profile):
        obscure("profile_selection_conflict")
    for key in tuple(values):
        names = environment_spellings(key, "spring")
        selected = {environment[n] for n in names if n in environment}
        if selected:
            values[key] = next(iter(selected)) if len(selected) == 1 else None
        elif any(
            name.startswith(prefix)
            for name in names
            for prefix in workload.environment_unknown_prefixes
        ):
            values[key] = None
    lookup = {k: v if v is not None else "${MAZE_UNRESOLVED}" for k, v in values.items()}
    lookup.update((k, v if v is not None else "${MAZE_UNRESOLVED}") for k, v in environment.items())
    lookup["maze.selected-context"] = "true"
    for key, value in tuple(values.items()):
        if value is None:
            continue
        expression_names = re.findall(r"\$\{([^{}:]+)", value)
        if any(
            name not in lookup
            and any(name.startswith(prefix) for prefix in workload.environment_unknown_prefixes)
            for name in expression_names
        ):
            values[key] = None
            continue
        expanded = expand(lookup, value)
        values[key] = None if "${" in expanded or "#{" in expanded else expanded
    if set(workload.limits) & {
        "startup_override",
        "dockerfile_startup",
        "dockerfile_environment",
        "dockerfile_selection",
    }:
        obscure("startup_configuration_unresolved")
    higher_sources = {
        "SPRING_APPLICATION_JSON",
        "JAVA_TOOL_OPTIONS",
        "JDK_JAVA_OPTIONS",
        "JAVA_OPTS",
        "JAVA_OPTIONS",
    }
    if any(
        key in environment
        or any(key.startswith(prefix) for prefix in workload.environment_unknown_prefixes)
        for key in higher_sources
    ):
        obscure("higher_configuration_source_unresolved")
    return MountedConfiguration(
        workload.id,
        profile,
        tuple(sorted(values.items())),
        tuple(sources),
        tuple(dict.fromkeys(inputs)),
        tuple(sorted(limits)),
        "spring",
    )
