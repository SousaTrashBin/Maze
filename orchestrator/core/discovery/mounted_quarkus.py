"""Bounded Quarkus properties/YAML sources with local locations and source ordinals."""

import hashlib
import re
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import yaml

from orchestrator.core.discovery.config import configuration_documents, environment_spellings
from orchestrator.core.discovery.default_configuration import default_configuration_locations
from orchestrator.core.discovery.deployment import ContextInput
from orchestrator.core.discovery.dockerfile import local_input
from orchestrator.core.discovery.mounted_configuration import MountedConfiguration
from orchestrator.core.discovery.resolution import expand
from orchestrator.core.source import contained

if TYPE_CHECKING:
    from orchestrator.core.discovery.kubernetes import KubernetesWorkload


def mounted_quarkus_configuration(
    target: Path, workload: "KubernetesWorkload", *, profile: str
) -> MountedConfiguration:
    target = target.resolve()
    environment = dict(workload.environment)
    limits: set[str] = set()
    sources: list[str] = []
    inputs = list(workload.inputs)
    values: dict[str, tuple[tuple[int, int, int, int], str | None]] = {}
    opaque = False
    yaml_enabled = False
    if workload.application is not None:
        from orchestrator.core.discovery.maven import projects

        for pom, project in projects(target):
            if pom.parent.relative_to(target).as_posix() == workload.application:
                yaml_enabled = any(
                    d.group_id == "io.quarkus" and d.artifact_id == "quarkus-config-yaml"
                    for d in project.dependencies
                )
                local_input(target, pom)
                inputs.append(
                    ContextInput(
                        pom.relative_to(target).as_posix(),
                        hashlib.sha256(pom.read_bytes()).hexdigest(),
                    )
                )

    def unknown(reason: str) -> None:
        nonlocal opaque
        opaque = True
        limits.add(reason)

    def consume(
        text: str, label: str, default_ordinal: int, order: int, variant: int
    ) -> int | None:
        if len(text) > 1048576:
            unknown("mounted_configuration_unsupported")
            return None
        suffix = PurePosixPath(label).suffix
        if suffix == ".properties" and "\\" in text:
            unknown("properties_escape_unsupported")
            return None
        try:
            if suffix in {".yaml", ".yml"}:
                if not yaml_enabled:
                    unknown("yaml_extension_unresolved")
                if any(
                    isinstance(t, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken))
                    for t in yaml.scan(text)
                ):
                    unknown("mounted_yaml_alias_unsupported")
                    return None
                pending = [(node, 0) for node in yaml.compose_all(text) if node is not None]
                count = 0
                while pending:
                    node, depth = pending.pop()
                    count += 1
                    if (
                        count > 10000
                        or depth > 32
                        or not isinstance(node, (yaml.MappingNode, yaml.ScalarNode))
                        or node.tag == "tag:yaml.org,2002:null"
                    ):
                        unknown("mounted_yaml_structure_unsupported")
                        return None
                    if isinstance(node, yaml.MappingNode):
                        pending.extend((value, depth + 1) for _, value in node.value)
            documents, pairs, unsupported = configuration_documents(text, suffix)
            if suffix != ".properties":
                if len(documents) != 1:
                    unknown("mounted_yaml_documents_unsupported")
                    return None
                pairs = list(documents[0].items())
        except (ValueError, yaml.YAMLError, RecursionError):
            unknown("mounted_configuration_invalid")
            return None
        if unsupported:
            unknown("mounted_configuration_unsupported")
            return None
        raw_ordinal = [v for k, v in pairs if k == "config_ordinal"]
        try:
            ordinal = int(raw_ordinal[0]) if raw_ordinal else default_ordinal
            if len(set(raw_ordinal)) > 1 or not -2147483648 <= ordinal <= 2147483647:
                raise ValueError()
        except ValueError:
            unknown("configuration_ordinal_unresolved")
            return None
        sources.append(label)
        layer: dict[str, tuple[int, str | None]] = {}
        for key, value in pairs:
            priority = 0
            if key.startswith("%"):
                selected, separator, key = key[1:].partition(".")
                if not separator or not re.fullmatch(r"[\w-]+", selected):
                    unknown("profile_composition_unsupported")
                    continue
                if selected != profile:
                    continue
                priority = 1
                if key in {"config_ordinal", "quarkus.profile"}:
                    unknown("profile_bootstrap_unsupported")
            key = key.replace('"', "")
            if key in {
                "quarkus.config.locations",
                "quarkus.config.profile.parent",
                "quarkus.test.profile",
            }:
                unknown("configuration_composition_unsupported")
            previous = layer.get(key)
            if previous is not None and previous[0] > priority:
                continue
            if previous is not None and previous[0] == priority and previous[1] != value:
                layer[key] = priority, None
                limits.add("configuration_property_conflict")
            else:
                layer[key] = priority, value
        for key, (priority, selected_value) in layer.items():
            rank = ordinal, order, variant, priority
            previous_source = values.get(key)
            if previous_source is None or rank > previous_source[0]:
                values[key] = rank, selected_value
            elif rank == previous_source[0] and selected_value != previous_source[1]:
                values[key] = rank, None
                limits.add("configuration_source_tie")
        return ordinal

    if not re.fullmatch(r"[\w-]+", profile):
        return MountedConfiguration(
            workload.id,
            profile,
            (),
            (),
            workload.inputs,
            ("profile_selection_unsupported",),
            "quarkus",
        )
    if workload.application is not None:
        root = contained(target.resolve(), workload.application) / "src/main/resources"
        if (root / "application.yaml").is_file() and (root / "application.yml").is_file():
            unknown("yaml_formats_ambiguous")
        for filename, ordinal in (
            ("META-INF/microprofile-config.properties", 100),
            ("application.properties", 250),
            ("application.yaml", 255),
            ("application.yml", 255),
            ("META-INF/microprofile-config.yaml", 110),
            ("META-INF/microprofile-config.yml", 110),
        ):
            base = root / filename
            if base.is_file():
                local_input(target, base)
                base_ordinal = consume(
                    base.read_text(), base.relative_to(target).as_posix(), ordinal, -1, 0
                )
                inputs.append(
                    ContextInput(
                        base.relative_to(target).as_posix(),
                        hashlib.sha256(base.read_bytes()).hexdigest(),
                    )
                )
                if filename.startswith("application.") and base_ordinal is not None:
                    variant_file = base.with_name("application-" + profile + base.suffix)
                    if variant_file.is_file():
                        local_input(target, variant_file)
                        consume(
                            variant_file.read_text(),
                            variant_file.relative_to(target).as_posix(),
                            base_ordinal + 1,
                            -1,
                            1,
                        )
                        inputs.append(
                            ContextInput(
                                variant_file.relative_to(target).as_posix(),
                                hashlib.sha256(variant_file.read_bytes()).hexdigest(),
                            )
                        )
    locations = environment.get("QUARKUS_CONFIG_LOCATIONS")
    location_sources: list[tuple[str, int]] = []
    if workload.working_directory is not None or "QUARKUS_CONFIG_LOCATIONS" not in environment:
        discovered = default_configuration_locations(workload, "quarkus", profile)
        limits.update(discovered.limits)
        location_sources.extend(
            ("file:" + file, 260 if file.endswith(".properties") else 265)
            for file in discovered.files
        )
        if not discovered.complete:
            unknown("default_locations_unresolved")
    if locations is None:
        if "QUARKUS_CONFIG_LOCATIONS" in environment:
            unknown("mounted_locations_unselected")
    else:
        location_sources.extend((location, 300) for location in locations.split(","))
    expanded_locations: list[tuple[str, int]] = []
    yaml_folders: dict[str, set[str]] = {}
    for location, _ in location_sources:
        yaml_path = PurePosixPath(urlsplit(location).path)
        if yaml_path.suffix in {".yaml", ".yml"}:
            yaml_folders.setdefault(str(yaml_path.with_suffix("")), set()).add(yaml_path.suffix)
    if any(len(formats) > 1 for formats in yaml_folders.values()):
        unknown("yaml_formats_ambiguous")
    for location, ordinal in location_sources:
        directory_uri = urlsplit(location)
        if (
            location.endswith("/")
            and directory_uri.scheme == "file"
            and not (directory_uri.netloc or directory_uri.query or directory_uri.fragment)
            and directory_uri.path.startswith("/")
            and ".." not in directory_uri.path.split("/")
            and not any(c in location for c in "$*;%\\")
        ):
            folder = directory_uri.path
            covered = any(
                m.covered_directory == folder.rstrip("/") and not m.limits for m in workload.mounts
            )
            directory_files = [
                m.path
                for m in workload.mounts
                if m.key is not None
                and str(PurePosixPath(m.path).parent) == folder.rstrip("/")
                and PurePosixPath(m.path).name
                in {"application.properties", "application.yaml", "application.yml"}
            ]
            if (
                not covered
                or len(directory_files) != 1
                or any(
                    m.key is None
                    and m.covered_directory is None
                    and (
                        m.path == folder.rstrip("/")
                        or m.path.startswith(folder)
                        or folder.startswith(m.path.rstrip("/") + "/")
                    )
                    for m in workload.mounts
                )
            ):
                unknown("mounted_directory_unresolved")
            supported_names = {
                "application" + suffix for suffix in (".properties", ".yaml", ".yml")
            } | {"application-" + profile + suffix for suffix in (".properties", ".yaml", ".yml")}
            if any(
                m.key is not None
                and str(PurePosixPath(m.path).parent) == folder.rstrip("/")
                and PurePosixPath(m.path).suffix in {".properties", ".yaml", ".yml"}
                and PurePosixPath(m.path).name not in supported_names
                for m in workload.mounts
            ):
                unknown("mounted_directory_contents_unsupported")
            expanded_locations.extend(("file:" + p, ordinal) for p in directory_files)
        else:
            expanded_locations.append((location, ordinal))
    for order, (location, location_ordinal) in enumerate(expanded_locations):
        if any(c in location for c in ("$", "*", ";", "%", "\\")):
            unknown("mounted_location_unsupported")
            continue
        uri = urlsplit(location.strip())
        if (
            uri.scheme != "file"
            or uri.netloc
            or uri.query
            or uri.fragment
            or not uri.path.startswith("/")
            or ".." in uri.path.split("/")
        ):
            unknown("mounted_location_unsupported")
            continue
        if PurePosixPath(uri.path).suffix not in {".properties", ".yaml", ".yml"}:
            unknown("mounted_format_unsupported")
            continue
        paths = [
            uri.path,
            str(
                PurePosixPath(uri.path).with_name(
                    PurePosixPath(uri.path).stem + "-" + profile + PurePosixPath(uri.path).suffix
                )
            ),
        ]
        base_ordinal = None
        for variant, path in enumerate(paths):
            if variant and base_ordinal is None:
                unknown("profile_base_unresolved")
                continue
            matches = [m for m in workload.mounts if m.path == path and m.key is not None]
            if (
                not matches
                and variant
                and any(
                    m.covered_directory is not None
                    and not m.limits
                    and path.startswith(m.covered_directory.rstrip("/") + "/")
                    for m in workload.mounts
                )
                and not any(
                    m.key is None
                    and m.covered_directory is None
                    and (path == m.path or path.startswith(m.path.rstrip("/") + "/"))
                    for m in workload.mounts
                )
            ):
                continue
            if len(matches) != 1 or matches[0].content is None or matches[0].limits:
                unknown("mounted_location_unresolved")
                continue
            loaded_ordinal = consume(
                matches[0].content,
                path,
                base_ordinal + 1 if variant and base_ordinal is not None else location_ordinal,
                order,
                variant,
            )
            if not variant:
                base_ordinal = loaded_ordinal
    properties: dict[str, str | None] = {}
    for key, (rank, value) in values.items():
        names = environment_spellings(key, "quarkus")
        candidates = {environment[name] for name in names if name in environment}
        if rank[0] < 300 and candidates:
            value = next(iter(candidates)) if len(candidates) == 1 else None
        elif (
            rank[0] == 300
            and candidates
            and (len(candidates) != 1 or next(iter(candidates)) != value)
        ):
            value = None
            limits.add("configuration_source_tie")
        elif (
            rank[0] <= 300
            and not candidates
            and any(
                name.startswith(prefix)
                for name in names
                for prefix in workload.environment_unknown_prefixes
            )
        ):
            value = None
            limits.add("environment_source_unresolved")
        properties[key] = value
    active = environment.get("QUARKUS_PROFILE", properties.get("quarkus.profile", profile))
    if (
        active != profile
        or "quarkus.profile" in properties
        and properties["quarkus.profile"] != profile
    ):
        unknown("profile_selection_conflict")
    higher = {
        "JAVA_TOOL_OPTIONS",
        "JDK_JAVA_OPTIONS",
        "JAVA_OPTS",
        "JAVA_OPTIONS",
        "CONFIG_ORDINAL",
        "QUARKUS_CONFIG_PROFILE_PARENT",
    }
    if any(
        k in environment or any(k.startswith(p) for p in workload.environment_unknown_prefixes)
        for k in higher
    ) or set(workload.limits) & {
        "startup_override",
        "dockerfile_startup",
        "dockerfile_environment",
        "dockerfile_selection",
    }:
        unknown("higher_configuration_source_unresolved")
    lookup = {k: v if v is not None else "${MAZE_UNRESOLVED}" for k, v in properties.items()}
    for key, value in environment.items():
        lookup.setdefault(key, value if value is not None else "${MAZE_UNRESOLVED}")
    lookup["maze.selected-context"] = "true"
    lookup.setdefault("quarkus.profile", profile)
    for key, value in tuple(properties.items()):
        if value is None:
            continue
        references = re.findall(r"\$\{([^{}:]+)", value)
        if any(
            r not in lookup and any(r.startswith(p) for p in workload.environment_unknown_prefixes)
            for r in references
        ):
            properties[key] = None
            continue
        expanded = expand(lookup, value)
        properties[key] = None if "${" in expanded or "#{" in expanded else expanded
    if opaque:
        properties = dict.fromkeys(properties)
    return MountedConfiguration(
        workload.id,
        profile,
        tuple(sorted(properties.items())),
        tuple(sources),
        tuple(dict.fromkeys(inputs)),
        tuple(sorted(limits)),
        "quarkus",
    )
