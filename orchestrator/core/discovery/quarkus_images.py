"""Declared Quarkus image alternatives, without selecting a runtime profile.

Only local application files and Maven application-name/version defaults are used.
Imports, parent profiles, conflicting assignments and dynamic image fields produce
no binding for the affected alternative. Returned paths identify declaration bytes,
never built artifacts or registry contents. Callers must reject cross-root collisions.
"""

import re
from dataclasses import dataclass
from pathlib import Path

from orchestrator.core.analysis.base_validator import TargetPath
from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.discovery.config import _selected_documents
from orchestrator.core.discovery.dockerfile import local_input
from orchestrator.core.discovery.image_recipes import _ancestors, image_key
from orchestrator.core.discovery.maven import _expand, _items, _read_pom, projects

_PREFIX = "quarkus.container-image."
_IMAGE_KEYS = frozenset(
    _PREFIX + name for name in ("image", "registry", "group", "name", "tag", "additional-tags")
) | {"quarkus.application.name", "quarkus.application.version"}
_BARRIERS = frozenset(
    {
        "quarkus.config.locations",
        "quarkus.config.profile.parent",
        "quarkus.profile",
        "smallrye.config.locations",
    }
)
_SEGMENT = r"[a-z0-9]+(?:[._-][a-z0-9]+)*"
_TAG = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}"
_REGISTRY = r"[a-z0-9]+(?:[.-][a-z0-9]+)*(?::[0-9]+)?"


@dataclass(frozen=True, slots=True)
class QuarkusImageBinding:
    image: str
    root: str
    inputs: tuple[str, ...]
    profile: str | None


def _declarations(
    target: Path, directory: Path, *, yaml_enabled: bool
) -> tuple[dict[str | None, dict[str, set[str]]], tuple[str, ...]] | None:
    variants: dict[str | None, dict[str, set[str]]] = {None: {}}
    inputs = []
    resources = directory / "src/main/resources"
    for path in sorted(resources.glob("application*")):
        match = re.fullmatch(r"application(?:-([A-Za-z0-9_-]+))?\.(properties|ya?ml)", path.name)
        if match is None:
            continue
        if path.suffix in {".yml", ".yaml"} and not yaml_enabled:
            continue
        if match[1] is not None and not (resources / ("application" + path.suffix)).is_file():
            continue
        local_input(target, path)
        try:
            documents, pairs, unsupported = _selected_documents(path)
        except ValueError:
            return None
        if unsupported:
            return None
        inputs.append(path.relative_to(target).as_posix())
        file_profile = match[1]
        for document in documents:
            for key, value in pairs if path.suffix == ".properties" else document.items():
                profile = file_profile
                if key.startswith("%"):
                    profile, separator, key = key[1:].partition(".")
                    if not separator or not re.fullmatch(r"[A-Za-z0-9_-]+", profile):
                        if key in _IMAGE_KEYS or key in _BARRIERS:
                            return None
                        continue
                    if file_profile is not None and profile != file_profile:
                        return None
                variants.setdefault(profile, {}).setdefault(key, set()).add(value)
    return variants, tuple(inputs)


def _image(values: dict[str, str]) -> str | None:
    def literal(key: str) -> str:
        return _expand(values.get(key), values)

    if _PREFIX + "image" in values:
        image = literal(_PREFIX + "image")
        repository, separator, tag = image.rpartition(":")
        if not separator or "/" in tag:
            repository, tag = image, "latest"
        segments = repository.split("/")
        if len(segments) > 1 and re.fullmatch(_REGISTRY, segments[0]):
            segments = segments[1:]
        if (
            not segments
            or not all(re.fullmatch(_SEGMENT, segment) for segment in segments)
            or not re.fullmatch(_TAG, tag)
        ):
            return None
        return image_key(image)
    registry = literal(_PREFIX + "registry")
    group = literal(_PREFIX + "group")
    name = literal(_PREFIX + "name") or literal("quarkus.application.name")
    tag = literal(_PREFIX + "tag") or literal("quarkus.application.version")
    # Never infer a username-derived group or a registry from the build machine.
    if (
        _PREFIX + "group" not in values
        or not re.fullmatch(_REGISTRY, registry)
        or group
        and not all(re.fullmatch(_SEGMENT, item) for item in group.split("/"))
        or not re.fullmatch(_SEGMENT, name)
        or not re.fullmatch(_TAG, tag)
    ):
        return None
    return "/".join(part for part in (registry, group, name) if part) + ":" + tag


def quarkus_images(target: TargetPath) -> tuple[QuarkusImageBinding, ...]:
    """Return exact declared alternatives; never assume prod or resolve imported config."""
    target = Path(target).resolve()
    bindings = []
    for pom, project in projects(target, cache=ExtractionCache(target)):
        if project.packaging == "pom" or not any(
            dependency.group_id == "io.quarkus" and dependency.artifact_id.startswith("quarkus-")
            for dependency in project.dependencies
        ):
            continue
        parsed = _declarations(
            target,
            pom.parent,
            yaml_enabled=any(
                dependency.coordinates == ("io.quarkus", "quarkus-config-yaml")
                for dependency in project.dependencies
            ),
        )
        if parsed is None:
            continue
        variants, sources = parsed
        base = variants[None]
        dependencies = set(_IMAGE_KEYS)
        for _ in range(32):
            expanded = dependencies | {
                match[1]
                for declarations in variants.values()
                for key, options in declarations.items()
                if key in dependencies
                for value in options
                for match in re.finditer(r"\$\{([^{}:]+)\}", value)
            }
            if expanded == dependencies:
                break
            dependencies = expanded
        defaults = {
            "quarkus.application.name": _expand(project.artifact_id, project.properties),
            "quarkus.application.version": _expand(
                project.properties.get("project.version"), project.properties
            ),
        }
        ancestors = _ancestors(target, pom)
        # Profile-dependent Maven interpolation is not an unconditional app default.
        profile_properties = {
            key
            for path in ancestors
            for profile in _items((_read_pom(path).get("profiles") or {}).get("profile"))
            for key in (profile.get("properties") or {})
        }
        for name, expression in (
            ("name", project.artifact_id),
            ("version", project.properties.get("project.version", "")),
        ):
            referenced = {match[1] for match in re.finditer(r"\$\{([^{}]+)\}", expression)}
            for _ in range(32):
                expanded = referenced | {
                    match[1]
                    for key in referenced
                    for match in re.finditer(r"\$\{([^{}]+)\}", project.properties.get(key, ""))
                }
                if expanded == referenced:
                    break
                referenced = expanded
            if referenced.intersection(profile_properties):
                defaults["quarkus.application." + name] = "${MAZE_PROFILE_DEPENDENT}"
        if (_IMAGE_KEYS | _BARRIERS).intersection(set(project.properties) | profile_properties):
            continue
        inputs = tuple(p.relative_to(target).as_posix() for p in ancestors) + sources
        for profile, declarations in variants.items():
            if profile is not None and not dependencies.intersection(declarations):
                continue
            effective = base | declarations
            if any(key in effective for key in _BARRIERS):
                continue
            values = defaults | {
                key: next(iter(options)) if len(options) == 1 else "${MAZE_CONFLICT}"
                for key, options in effective.items()
            }
            image = _image(values)
            if image is None:
                continue
            bindings.append(
                QuarkusImageBinding(
                    image, pom.parent.relative_to(target).as_posix(), inputs, profile
                )
            )
    return tuple(bindings)
