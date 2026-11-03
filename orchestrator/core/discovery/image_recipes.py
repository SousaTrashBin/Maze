"""Declared local Maven image recipes, without invoking Maven or Docker."""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.discovery.dockerfile import build_arguments, local_input
from orchestrator.core.discovery.maven import _expand, _items, _read_pom, projects


@dataclass(frozen=True, slots=True)
class ImageRecipe:
    image: str
    root: str
    dockerfile: str
    inputs: tuple[str, ...]
    build_context: str | None = None
    build_args: tuple[tuple[str, str | None], ...] = ()


def image_key(image: str) -> str:
    if "@" not in image and ":" not in image.rsplit("/", 1)[-1]:
        return image + ":latest"
    return image


def _ancestors(root: Path, path: Path) -> tuple[Path, ...]:
    result: list[Path] = []
    while path not in result and len(result) < 32:
        local_input(root, path)
        result.append(path)
        parent = _read_pom(path).get("parent") or {}
        relative = parent.get("relativePath", "../pom.xml")
        if not relative:
            break
        candidate = (path.parent / relative).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            break
        document = _read_pom(local_input(root, candidate))
        group = document.get("groupId") or (document.get("parent") or {}).get("groupId")
        if (group, document.get("artifactId")) != (parent.get("groupId"), parent.get("artifactId")):
            break
        path = candidate
    return tuple(result)


def _configurations(document: dict[str, Any]) -> list[dict[str, Any]]:
    builds = [document.get("build") or {}]
    builds.extend(
        p.get("build") or {}
        for p in _items((document.get("profiles") or {}).get("profile"))
        if not p.get("properties")
    )
    configurations = []
    for build in builds:
        for section in (build, build.get("pluginManagement") or {}):
            for plugin in _items((section.get("plugins") or {}).get("plugin")):
                if (
                    plugin.get("artifactId") != "exec-maven-plugin"
                    or plugin.get("groupId", "org.codehaus.mojo") != "org.codehaus.mojo"
                ):
                    continue
                base = plugin.get("configuration") or {}
                configurations.append(base)
                configurations.extend(
                    base | (execution.get("configuration") or {})
                    for execution in _items((plugin.get("executions") or {}).get("execution"))
                )
    return configurations


def _build_properties(
    path: Path, ancestors: tuple[Path, ...], properties: dict[str, str]
) -> dict[str, str] | None:
    """Resolve only local, unconditional build fields and Maven's standard defaults."""
    fields = {
        "directory": "${project.basedir}/target",
        "finalName": "${project.artifactId}-${project.version}",
    }
    documents = [_read_pom(ancestor) for ancestor in reversed(ancestors)]
    for document in documents:
        build = document.get("build") or {}
        for name in fields:
            if name in build:
                if not isinstance(build[name], str):
                    return None
                fields[name] = build[name]
    resolved = properties | {"project.build." + name: value for name, value in fields.items()}
    for document in documents:
        for profile in _items((document.get("profiles") or {}).get("profile")):
            build = profile.get("build") or {}
            if any(
                name in build
                and (
                    not isinstance(build[name], str)
                    or _expand(build[name], resolved) != _expand(value, resolved)
                )
                for name, value in fields.items()
            ):
                return None
    directory = _expand(fields["directory"], resolved)
    if not directory or "$" in directory:
        return None
    resolved["project.build.directory"] = str(path.parent / directory)
    resolved["project.build.finalName"] = _expand(fields["finalName"], resolved)
    return resolved


def image_recipes(root: Path) -> tuple[ImageRecipe, ...]:
    root = root.resolve()
    recipes = []
    for path, project in projects(root, cache=ExtractionCache(root)):
        if project.packaging == "pom":
            continue
        ancestors = _ancestors(root, path)
        properties = dict(project.properties) | {
            "basedir": str(path.parent),
            "project.basedir": str(path.parent),
        }
        build_properties = _build_properties(path, ancestors, properties)
        if build_properties is None:
            continue
        properties = build_properties
        for ancestor in ancestors:
            for config in _configurations(_read_pom(ancestor)):
                executable = _expand(config.get("executable"), properties)
                raw_arguments = (config.get("arguments") or {}).get("argument", [])
                if isinstance(raw_arguments, str):
                    raw_arguments = [raw_arguments]
                if not isinstance(raw_arguments, list) or not all(
                    isinstance(a, str) for a in raw_arguments
                ):
                    continue
                arguments = [_expand(a, properties) for a in raw_arguments]
                if any(not a or "$" in a for a in arguments):
                    continue
                if any(a == "--target" or a.startswith("--target=") for a in arguments):
                    continue
                if (
                    Path(executable).name not in {"docker", "podman"}
                    or not arguments
                    or arguments[0] != "build"
                ):
                    continue
                if arguments.count("-t") != 1 or arguments.count("-f") != 1:
                    continue
                try:
                    image = arguments[arguments.index("-t") + 1]
                    name = arguments[arguments.index("-f") + 1]
                except IndexError:
                    continue
                directory = _expand(config.get("workingDirectory", str(path.parent)), properties)
                if not image or any("$" in value for value in (image, name, directory)):
                    continue
                dockerfile = (path.parent / directory / name).resolve()
                if not dockerfile.is_relative_to(root) or not dockerfile.is_file():
                    continue
                local_input(root, path.parent / directory / name)
                supplied = []
                index = 1
                context = None
                flags: set[str] = set()
                while index < len(arguments):
                    argument = arguments[index]
                    if argument in {"-t", "-f"}:
                        index += 2
                        continue
                    if argument == "--build-arg" and index + 1 < len(arguments):
                        index += 1
                        supplied.append(arguments[index])
                    elif argument.startswith("--build-arg="):
                        supplied.append(argument.removeprefix("--build-arg="))
                    elif argument == "--load" and argument not in flags:
                        flags.add(argument)
                    elif argument == "--platform" or argument.startswith("--platform="):
                        if "--platform" in flags:
                            context = None
                            break
                        flags.add("--platform")
                        if argument == "--platform":
                            index += 1
                            platform = arguments[index] if index < len(arguments) else ""
                        else:
                            platform = argument.removeprefix("--platform=")
                        if not re.fullmatch(r"[a-z0-9_-]+/[a-z0-9_-]+(?:/[a-z0-9_.-]+)?", platform):
                            context = None
                            break
                    elif argument.startswith("-") or context is not None:
                        context = None
                        break
                    else:
                        candidate = path.parent / directory / argument
                        if (
                            "$" in argument
                            or not candidate.resolve().is_relative_to(root)
                            or (
                                not candidate.is_dir()
                                and (
                                    candidate.exists()
                                    or candidate.resolve()
                                    != Path(properties["project.build.directory"]).resolve()
                                )
                            )
                        ):
                            context = None
                            break
                        try:
                            context = (
                                local_input(root, candidate).resolve().relative_to(root).as_posix()
                            )
                        except ValueError:
                            context = None
                            break
                    index += 1
                if context is None:
                    continue
                # An absent generated context is a declaration, never a byte fingerprint.
                parsed_arguments = build_arguments(supplied)
                declared_arguments: dict[str, set[str | None]] = {}
                for item in supplied:
                    key, separator, value = item.partition("=")
                    declared_arguments.setdefault(key, set()).add(value if separator else None)
                if any(len(values) > 1 for values in declared_arguments.values()):
                    continue
                recipes.append(
                    ImageRecipe(
                        image_key(image),
                        path.parent.relative_to(root).as_posix(),
                        dockerfile.relative_to(root).as_posix(),
                        tuple(p.relative_to(root).as_posix() for p in ancestors),
                        context,
                        tuple(sorted(parsed_arguments.items())),
                    )
                )
    return tuple(dict.fromkeys(recipes))
