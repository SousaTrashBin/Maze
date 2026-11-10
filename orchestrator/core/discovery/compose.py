"""Read local Compose declarations and bounded environment inputs without Docker execution.

Literal environment values are transient inputs and may contain credentials;
consumers must normalize them before persisting any derived facts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from orchestrator.core.analysis.cache import ExtractionCache

from yaml.nodes import MappingNode, Node, SequenceNode

from orchestrator.core.discovery.compose_assembly import companion_files, load_layers, merge_layers
from orchestrator.core.discovery.compose_environment import read_environment
from orchestrator.core.discovery.compose_networks import ComposeNetwork, network_membership
from orchestrator.core.discovery.container_launch import java_launch, launch_tokens
from orchestrator.core.discovery.dockerfile import (
    build_arguments,
    literal_working_directory,
    read_dockerfile,
)
from orchestrator.core.discovery.dockerfile_artifacts import artifact_ownership
from orchestrator.core.discovery.health import HealthCheck, compose_health
from orchestrator.core.discovery.image_recipes import image_key, image_recipes
from orchestrator.core.discovery.quarkus_images import quarkus_images
from orchestrator.core.presentation import SourceExcerpt

COMPOSE_NAMES = frozenset(
    {"compose.yml", "compose.yaml", "docker-compose.yml", "docker-compose.yaml"}
)
IGNORED = frozenset(
    {
        ".git",
        ".github",
        ".venv",
        "node_modules",
        "target",
        "build",
        "test",
        "tests",
        "helm",
        "charts",
        "templates",
        "__pycache__",
    }
)


@dataclass(frozen=True, slots=True)
class ComposeVolume:
    source: str | None
    target: str
    type: str
    declaration: SourceExcerpt | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class ComposeService:
    name: str
    root: str | None
    environment: tuple[tuple[str, str], ...]
    volumes: tuple[ComposeVolume, ...]
    file: str
    volume_identity_supported: bool = True
    environment_sources: tuple[tuple[str, str, SourceExcerpt], ...] = ()
    unresolved_environment: tuple[str, ...] = ()
    configuration_limits: tuple[str, ...] = ()
    inputs: tuple[str, ...] = ()
    ownership_origin: str | None = None
    dockerfile: str | None = None
    networks: tuple[ComposeNetwork, ...] = ()
    network_limits: tuple[str, ...] = ()
    deployment_limits: tuple[str, ...] = ()
    startup_dependencies: tuple[str, ...] = ()
    health: HealthCheck = HealthCheck()


@dataclass(frozen=True, slots=True)
class ComposeApplication:
    services: tuple[ComposeService, ...]


def _volumes(value: Any, sources: tuple[SourceExcerpt, ...] = ()) -> tuple[ComposeVolume, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ValueError("Invalid Compose volumes declaration")
    volumes = []
    for index, entry in enumerate(value):
        declaration = sources[index] if index < len(sources) else None
        if isinstance(entry, str):
            if "$" in entry:
                continue
            parts = entry.split(":")
            if len(parts) == 1:
                volumes.append(ComposeVolume(None, parts[0], "volume", declaration))
            elif len(parts) in {2, 3}:
                source, target = parts[:2]
                volumes.append(
                    ComposeVolume(
                        source,
                        target,
                        "bind" if source.startswith((".", "/", "~")) else "volume",
                        declaration,
                    )
                )
            else:
                raise ValueError("Unsupported Compose volume path")
        elif isinstance(entry, dict):
            mount_target, mount_source, mount_kind = (
                entry.get("target"),
                entry.get("source"),
                entry.get("type", "volume"),
            )
            if not isinstance(mount_target, str) or not mount_target:
                raise ValueError("Invalid Compose volume mount_target")
            if mount_source is not None and not isinstance(mount_source, str):
                raise ValueError("Invalid Compose volume mount_source")
            if not isinstance(mount_kind, str):
                raise ValueError("Invalid Compose volume type")
            if "$" not in mount_target and (mount_source is None or "$" not in mount_source):
                volumes.append(ComposeVolume(mount_source, mount_target, mount_kind, declaration))
        else:
            raise ValueError("Invalid Compose volume entry")
    return tuple(volumes)


def _build_root(build: Any, directory: Path, root: Path) -> str | None:
    if build is None:
        return None
    context = build.get("context", ".") if isinstance(build, dict) else build
    if not isinstance(context, str):
        raise ValueError("Invalid Compose build context")
    if "$" in context or "://" in context or context.startswith(("git@", "service:")):
        return None
    candidate = (directory / context).resolve()
    if not candidate.is_relative_to(root) or not candidate.is_dir():
        return None
    return candidate.relative_to(root).as_posix()


def _node_value(node: Node | None, key: str) -> Node | None:
    if isinstance(node, MappingNode):
        return next((v for k, v in reversed(node.value) if k.value == key), None)
    return None


def _excerpt(text: str, file: str, start: Node, end: Node | None = None) -> SourceExcerpt:
    """Capture the selected YAML span; exclude unrelated values on flow-style lines."""
    finish = (end or start).end_mark
    begin = start.start_mark
    prefix = text.splitlines()[begin.line][: begin.column]
    # Preserve a standalone list marker; flow-style prefixes may contain unrelated
    # values, so only the selected declaration and its original indentation survive.
    prefix = prefix if prefix.strip() in {"", "-"} else " " * begin.column
    content = prefix + text[begin.index : finish.index]
    return SourceExcerpt(file, begin.line + 1, content)


def _declaration_sources(
    text: str, file: str, node: Node | None
) -> tuple[tuple[tuple[str, str, SourceExcerpt], ...], tuple[SourceExcerpt, ...]]:
    environment = _node_value(node, "environment")
    entries: list[tuple[str, str, SourceExcerpt]] = []
    if isinstance(environment, MappingNode):
        entries = [
            (
                str(k.value),
                str(v.value),
                _excerpt(text, file, v)
                if v.start_mark.index < k.start_mark.index
                else _excerpt(text, file, k, v),
            )
            for k, v in environment.value
        ]
    elif isinstance(environment, SequenceNode):
        entries = [
            (
                str(v.value).partition("=")[0],
                str(v.value).partition("=")[2],
                _excerpt(text, file, v),
            )
            for v in environment.value
        ]
    volumes = _node_value(node, "volumes")
    mounts = (
        tuple(_excerpt(text, file, v) for v in volumes.value)
        if isinstance(volumes, SequenceNode)
        else ()
    )
    return tuple(entries), mounts


def read_compose(target: Path, *, cache: ExtractionCache | None = None) -> ComposeApplication:
    """Discover default Compose files and safe local build contexts only."""
    target = target.resolve()

    if (
        cache is not None
        and cache.target.resolve() == target
        and (cache.deployment_context is None or cache.deployment_context.compose_files is None)
    ):
        return ComposeApplication(())
    selected = (
        cache.deployment_context.compose_files
        if cache is not None
        and cache.target.resolve() == target
        and cache.deployment_context is not None
        else None
    )
    if selected and Path(selected[0]).suffix not in {".yaml", ".yml"}:
        raise ValueError("Selected Compose assembly must start with a base declaration")
    if (
        selected is not None
        and cache is not None
        and cache.deployment_context is not None
        and cache.deployment_context.target.resolve() != target
    ):
        raise ValueError("Selected Compose context belongs to another source root")
    active_profiles = (
        cache.deployment_context.compose_profiles
        if cache is not None and cache.deployment_context is not None and selected is not None
        else None
    )
    services = []
    recipes = None
    quarkus_bindings = None
    for path in sorted(target.rglob("*")):
        relative = path.relative_to(target)
        if selected is not None and relative.as_posix() not in selected:
            continue
        if (
            path.name not in COMPOSE_NAMES
            and (selected is None or relative.as_posix() != selected[0])
        ) or any(p in IGNORED or p.startswith(".") for p in relative.parts[:-1]):
            continue
        if not path.resolve().is_relative_to(target):
            raise ValueError("Compose file escapes source directory")
        paths = (
            tuple(target / file for file in selected)
            if selected is not None
            else (path, *companion_files(target, path))
        )
        if selected is not None and relative.as_posix() != selected[0]:
            continue
        layers = load_layers(target, paths)
        data = merge_layers(layers)
        text, nodes = layers[0].text, layers[0].nodes
        if not isinstance(data, dict):
            raise ValueError(f"Invalid Compose services declaration: {relative}")
        legacy = "services" not in data and not {
            "version",
            "name",
            "networks",
            "volumes",
            "configs",
            "secrets",
            "include",
        }.intersection(data)
        declarations = data if legacy else data.get("services")
        if (
            not isinstance(declarations, dict)
            or legacy
            and (
                not declarations
                or any(
                    not isinstance(v, dict) or not {"image", "build"}.intersection(v)
                    for v in declarations.values()
                )
            )
        ):
            raise ValueError(f"Invalid Compose services declaration: {relative}")
        service_nodes = nodes if legacy else _node_value(nodes, "services")
        for name, declaration in declarations.items():
            if not isinstance(name, str) or not name or not isinstance(declaration, dict):
                raise ValueError(f"Invalid Compose service: {relative}")
            declared_profiles = declaration.get("profiles", [])
            if active_profiles is not None:
                if not isinstance(declared_profiles, list) or not all(
                    isinstance(p, str) for p in declared_profiles
                ):
                    raise ValueError("Invalid Compose profiles")
                if declared_profiles and not set(declared_profiles).intersection(active_profiles):
                    continue
            environment_sources, volume_sources = _declaration_sources(
                text, relative.as_posix(), _node_value(service_nodes, name)
            )
            for layer in layers[1:]:
                sources, _ = _declaration_sources(
                    layer.text, layer.file, _node_value(_node_value(layer.nodes, "services"), name)
                )
                environment_sources += sources
            environment = read_environment(target, path, declaration)
            build_root = _build_root(declaration.get("build"), path.parent, target)
            recipe_inputs: tuple[str, ...] = ()
            recipe_dockerfile: str | None = None
            recipe = None
            quarkus_binding = False
            ownership_limits: tuple[str, ...] = ()
            if declaration.get("build") is None and isinstance(declaration.get("image"), str):
                if recipes is None:
                    recipes = image_recipes(target)
                matches = [r for r in recipes if r.image == image_key(declaration["image"])]
                if quarkus_bindings is None:
                    quarkus_bindings = quarkus_images(target)
                declared = [
                    binding
                    for binding in quarkus_bindings
                    if binding.image == image_key(declaration["image"])
                ]
                conflicting_owners = (
                    len({item.root for item in matches} | {item.root for item in declared}) > 1
                )
                if conflicting_owners:
                    ownership_limits = ("image_ownership",)
                elif len(set(matches)) == 1:
                    build_root = matches[0].root
                    recipe = matches[0]
                    recipe_dockerfile = matches[0].dockerfile
                    recipe_inputs = matches[0].inputs
                elif matches:
                    ownership_limits = ("image_ownership",)
                else:
                    owners = {binding.root for binding in declared}
                    if len(owners) == 1:
                        build_root = next(iter(owners))
                        recipe_inputs = tuple(
                            sorted({item for binding in declared for item in binding.inputs})
                        )
                        quarkus_binding = True
                        ownership_limits = ("image_startup_unverified",)
                    elif owners:
                        ownership_limits = ("image_ownership",)
            defaults: dict[str, str | None] = {}
            docker_limits: tuple[str, ...] = ownership_limits
            docker_inputs: tuple[str, ...] = ()
            artifact_inputs: tuple[str, ...] = ()
            artifact_limits: tuple[str, ...] = ()
            artifact_origin = False
            facts = None
            entrypoint = command = None
            directory = None
            if build_root is not None:
                build = declaration.get("build")
                docker_name = (
                    build.get("dockerfile", "Dockerfile")
                    if isinstance(build, dict)
                    else "Dockerfile"
                )
                if isinstance(build, dict) and any(
                    key in build for key in ("target", "dockerfile_inline")
                ):
                    docker_limits = ("dockerfile_selection",)
                elif (
                    not quarkus_binding and isinstance(docker_name, str) and "$" not in docker_name
                ):
                    dockerfile = (
                        target / recipe_dockerfile
                        if recipe_dockerfile
                        else target / build_root / docker_name
                    )
                    if dockerfile.is_file():
                        facts = read_dockerfile(
                            target,
                            dockerfile,
                            build_args=(
                                dict(recipe.build_args)
                                if recipe
                                else build_arguments(build.get("args"))
                                if isinstance(build, dict)
                                else {}
                            ),
                            build_context=target
                            / ((recipe.build_context or build_root) if recipe else build_root),
                        )
                        defaults.update(facts.environment)
                        docker_limits += tuple(
                            limit for limit in facts.limits if limit != "dockerfile_startup"
                        )
                        entrypoint, command, directory = (
                            facts.entrypoint,
                            facts.command,
                            facts.working_directory,
                        )
                        docker_inputs = (dockerfile.resolve().relative_to(target).as_posix(),)
            launch_override = False
            if declaration.get("entrypoint") is not None:
                entrypoint, command = launch_tokens(declaration["entrypoint"]), None
                launch_override = True
            if declaration.get("command") is not None:
                command = launch_tokens(declaration["command"])
                launch_override = True
            if "working_dir" in declaration:
                value = declaration["working_dir"]
                directory = literal_working_directory(value) if isinstance(value, str) else None
            launch = java_launch(entrypoint, command, directory, required=launch_override)
            docker_limits += launch.limits
            if facts is not None:
                ownership = artifact_ownership(
                    target, facts.copies, launch.artifact, unresolved=bool(facts.artifact_limits)
                )
                artifact_limits = (*facts.artifact_limits, *ownership.limits)
                artifact_inputs = ownership.inputs
                if ownership.root is not None:
                    if recipe_dockerfile and build_root != ownership.root:
                        build_root = None
                        artifact_limits += ("artifact_ownership_ambiguous",)
                    else:
                        build_root = ownership.root
                        artifact_origin = not recipe_dockerfile
                elif "artifact_ownership_ambiguous" in ownership.limits:
                    build_root = None
            defaults.update(dict(environment.values))
            defaults.update((key, None) for key in environment.unresolved)
            networks, network_limits = network_membership(
                relative.as_posix(), name, declaration, data.get("networks")
            )
            depends_on = declaration.get("depends_on") or []
            if not isinstance(depends_on, (dict, list)) or not all(
                isinstance(name, str) for name in depends_on
            ):
                raise ValueError("Compose depends_on must name services")
            health = facts.health if facts else HealthCheck(file=relative.as_posix())
            if "healthcheck" in declaration:
                health_file = next(
                    (
                        layer.file
                        for layer in reversed(layers)
                        if "healthcheck" in (layer.data.get("services", layer.data).get(name) or {})
                    ),
                    relative.as_posix(),
                )
                health = compose_health(declaration["healthcheck"], health, health_file)
                if any(
                    field.startswith(name + ".healthcheck")
                    for layer in layers
                    for field in layer.unresolved_fields
                ):
                    health = HealthCheck(file=health_file)
            services.append(
                ComposeService(
                    name,
                    build_root,
                    tuple(sorted((k, v) for k, v in defaults.items() if v is not None)),
                    _volumes(declaration.get("volumes"), volume_sources),
                    relative.as_posix(),
                    environment_sources=environment_sources,
                    unresolved_environment=tuple(
                        sorted(k for k, v in defaults.items() if v is None)
                    ),
                    networks=networks,
                    startup_dependencies=tuple(depends_on),
                    network_limits=network_limits,
                    deployment_limits=artifact_limits
                    + tuple(
                        field
                        for layer in layers
                        for field in layer.unresolved_fields
                        if field.startswith(name + ".") or field.startswith("networks.")
                    ),
                    inputs=(
                        *environment.inputs,
                        *(p for layer in layers for p in layer.inputs),
                        *docker_inputs,
                        *recipe_inputs,
                        *artifact_inputs,
                        *(layer.file for layer in layers[1:]),
                    ),
                    ownership_origin=(
                        "declared_quarkus_image"
                        if quarkus_binding
                        else "declared_maven_image_recipe"
                        if recipe_dockerfile
                        else "dockerfile_artifact_copy"
                        if artifact_origin
                        else "compose_build"
                    )
                    if build_root is not None
                    else None,
                    dockerfile=docker_inputs[0] if docker_inputs else None,
                    health=health,
                    configuration_limits=docker_limits
                    + tuple(
                        key
                        for key in (
                            "extends",
                            "profiles",
                            "configs",
                            "secrets",
                        )
                        if declaration.get(key) is not None
                        and (key != "profiles" or active_profiles is None)
                    ),
                    volume_identity_supported=not data.get("name")
                    and not any(
                        isinstance(v, dict) and (v.get("name") or v.get("external"))
                        for v in (data.get("volumes") or {}).values()
                    ),
                )
            )
    return ComposeApplication(tuple(services))
