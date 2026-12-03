"""Bounded Dockerfile declarations; never build images or execute instructions."""

import json
import posixpath
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from orchestrator.core.discovery.compose_environment import interpolate
from orchestrator.core.discovery.container_launch import java_launch, launch_tokens
from orchestrator.core.discovery.dockerfile_artifacts import ArtifactCopy, copied_sources
from orchestrator.core.discovery.health import HealthCheck, HealthState, compose_health


@dataclass(frozen=True, slots=True)
class DockerfileFacts:
    environment: tuple[tuple[str, str | None], ...]
    limits: tuple[str, ...]
    working_directory: str | None = None
    entrypoint: tuple[str, ...] | None = None
    command: tuple[str, ...] | None = None
    copies: tuple[ArtifactCopy, ...] = ()
    artifact_limits: tuple[str, ...] = ()
    configuration_limits: tuple[str, ...] = ()
    health: HealthCheck = HealthCheck()


@dataclass(slots=True)
class _Stage:
    environment: dict[str, str | None]
    arguments: dict[str, str | None]
    limits: list[str]
    directory: str | None = None
    entrypoint: tuple[str, ...] | None = None
    command: tuple[str, ...] | None = None
    copies: list[ArtifactCopy] = field(default_factory=list)
    artifact_limits: list[str] = field(default_factory=list)
    configuration_limits: list[str] = field(default_factory=list)
    health: HealthCheck = HealthCheck()


def build_arguments(value: Any) -> dict[str, str | None]:
    if value is None:
        return {}
    if isinstance(value, list):
        pairs: dict[str, str | None] = {}
        for item in value:
            if not isinstance(item, str):
                raise ValueError("Invalid Docker build argument")
            key, separator, content = item.partition("=")
            pairs[key] = content if separator else None
        value = pairs
    if not isinstance(value, dict):
        raise ValueError("Docker build arguments must be a mapping or list")
    result = {}
    for key, item in value.items():
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError("Invalid Docker build argument name")
        if item is not None and not isinstance(item, (str, int, float, bool)):
            raise ValueError("Invalid Docker build argument value")
        supplied = str(item) if item is not None else None
        result[key] = supplied if supplied is not None and "$" not in supplied else None
    return result


def literal_working_directory(value: str, base: str | None = None) -> str | None:
    if not value or any(c in value for c in ("$", "\\", "\0", "\n", "\r")):
        return None
    if not value.startswith("/") and base is None:
        return None
    return posixpath.normpath(posixpath.join(base or "/", value))


def local_input(root: Path, path: Path) -> Path:
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Docker input escapes source directory")
    for candidate in (path, *path.parents):
        if candidate.is_symlink():
            raise ValueError("Docker input contains symbolic links")
        if candidate == root:
            break
    return path


def read_dockerfile(
    root: Path,
    path: Path,
    *,
    build_args: dict[str, str | None] | None = None,
    build_context: Path | None = None,
) -> DockerfileFacts:
    path = local_input(root, path)
    build_args = build_arguments(build_args)
    context = local_input(root, build_context or path.parent).relative_to(root).as_posix()
    if path.stat().st_size > 1048576:
        raise ValueError("Dockerfile exceeds supported size")
    text = path.read_text(encoding="utf-8")
    if re.search(r"^\s*#\s*escape\s*=\s*`", text, re.MULTILINE):
        return DockerfileFacts((), ("dockerfile_syntax",))
    stages: dict[str, _Stage] = {}
    global_arguments: dict[str, str | None] = {}
    stage: _Stage | None = None
    alias: str | None = None
    stage_count = 0
    for number, line in enumerate(re.sub(r"\\\r?\n", " ", text).splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(maxsplit=1)
        instruction, value = parts[0], parts[1] if len(parts) > 1 else ""
        instruction = instruction.upper()
        if "<<" in value:
            return DockerfileFacts((), ("dockerfile_heredoc",))
        if instruction == "FROM":
            tokens = shlex.split(value)
            tokens = [t for t in tokens if not t.startswith("--")]
            if not tokens:
                raise ValueError("Dockerfile FROM is invalid")
            base = interpolate(tokens[0], global_arguments)
            inherited = stages.get((base or "").lower())
            stage = (
                _Stage(
                    dict(inherited.environment),
                    dict(inherited.arguments),
                    list(inherited.limits),
                    inherited.directory,
                    inherited.entrypoint,
                    inherited.command,
                    list(inherited.copies),
                    list(inherited.artifact_limits),
                    list(inherited.configuration_limits),
                    inherited.health,
                )
                if inherited
                else _Stage({}, {}, [])
            )
            if base is None:
                stage.limits.append("dockerfile_base")
            if not inherited:
                stage.health = HealthCheck(
                    HealthState.ABSENT if base == "scratch" else HealthState.UNKNOWN,
                    path.relative_to(root).as_posix(),
                )
            stages[str(stage_count)] = stage
            stage_count += 1
            alias = None
            if len(tokens) == 3 and tokens[1].upper() == "AS":
                alias = tokens[2].lower()
        elif instruction == "ARG":
            arguments = stage.arguments if stage else global_arguments
            declarations = shlex.split(value) or [""]
            for declaration in declarations:
                key, separator, content = declaration.partition("=")
                key = key.strip()
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                    raise ValueError("Invalid Dockerfile build argument")
                if key in build_args:
                    arguments[key] = build_args[key]
                elif separator:
                    arguments[key] = (
                        interpolate(content, arguments | (stage.environment if stage else {}))
                        if "\\" not in value
                        else None
                    )
                else:
                    arguments[key] = arguments.get(key, global_arguments.get(key))
        elif instruction == "WORKDIR" and stage is not None:
            tokens = shlex.split(value)
            expanded = (
                interpolate(tokens[0], stage.arguments | stage.environment)
                if len(tokens) == 1 and "\\" not in value
                else None
            )
            stage.directory = (
                literal_working_directory(expanded, stage.directory)
                if expanded is not None
                else None
            )
        elif instruction == "ENV":
            if stage is None:
                raise ValueError("Dockerfile ENV precedes FROM")
            tokens = shlex.split(value)
            if not tokens or len(tokens) == 1 and "=" not in tokens[0]:
                stage.limits.append("dockerfile_environment")
                continue
            if "=" not in tokens[0]:
                tokens = [tokens[0] + "=" + " ".join(tokens[1:])]
            previous = stage.arguments | stage.environment
            for token in tokens:
                key, separator, content = token.partition("=")
                if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                    stage.limits.append("dockerfile_environment")
                    continue
                stage.environment[key] = (
                    interpolate(content, previous) if "\\" not in value else None
                )
                if "\\" in value:
                    stage.limits.append("dockerfile_environment")
        elif instruction == "COPY" and stage is not None:
            options = []
            remainder = value
            while remainder.startswith("--"):
                option, _, remainder = remainder.partition(" ")
                options.append(option)
                remainder = remainder.lstrip()
            try:
                raw = json.loads(remainder) if remainder.startswith("[") else shlex.split(remainder)
            except ValueError:
                raw = None
            if (
                not isinstance(raw, list)
                or len(raw) < 2
                or not all(isinstance(t, str) for t in raw)
            ):
                raise ValueError("Invalid Dockerfile COPY")
            expanded_paths = [interpolate(t, stage.arguments | stage.environment) for t in raw]
            if (
                "\\" in value
                or any(v is None for v in expanded_paths)
                or any(
                    not o.startswith(("--from=", "--chown=", "--chmod=", "--link")) for o in options
                )
            ):
                stage.artifact_limits.append("dockerfile_copy_unresolved")
                continue
            tokens = [v for v in expanded_paths if v is not None]
            destination = literal_working_directory(tokens[-1], stage.directory)
            if len(tokens) > 2 and not tokens[-1].endswith("/"):
                raise ValueError("Multiple Dockerfile COPY sources require a directory destination")
            origin = next(
                (o.removeprefix("--from=") for o in options if o.startswith("--from=")), None
            )
            for source in tokens[:-1]:
                is_directory = source.endswith("/") or source in {".", "/"}
                if origin is not None:
                    previous_stage = stages.get(origin.lower())
                    if previous_stage is stage:
                        previous_stage = None
                    if previous_stage and previous_stage.artifact_limits:
                        stage.artifact_limits.append("dockerfile_copy_unresolved")
                    sources = (
                        copied_sources(tuple(previous_stage.copies), source)
                        if previous_stage
                        else ()
                    )
                elif ".." in source.split("/") or any(c in source for c in "$\\\0"):
                    sources = ()
                else:
                    local = local_input(root, root / context / source.lstrip("/"))
                    is_directory |= local.is_dir()
                    sources = (local.relative_to(root).as_posix(),)
                if destination is None or not sources:
                    stage.artifact_limits.append("dockerfile_copy_unresolved")
                    continue
                target = destination
                if not is_directory and tokens[-1].endswith("/"):
                    target = posixpath.join(destination, posixpath.basename(source))
                elif not is_directory and not destination.endswith((".jar", ".conf")):
                    stage.artifact_limits.append("dockerfile_copy_unresolved")
                    continue
                stage.copies.extend(ArtifactCopy(s, target, is_directory) for s in sources)
                if len(stage.copies) > 4096:
                    raise ValueError("Dockerfile COPY lineage exceeds supported size")
        elif instruction == "HEALTHCHECK" and stage is not None:
            file = path.relative_to(root).as_posix()
            location = 0 if re.search(r"\\\r?\n", text) else number
            if value == "NONE":
                stage.health = HealthCheck(HealthState.DISABLED, file, location)
            else:
                match = re.fullmatch(r"(?:--[\w-]+=[^\s]+\s+)*CMD\s+(.+)", value)
                test: str | list[Any] | None = None
                if match:
                    command = match[1]
                    try:
                        if command.startswith("["):
                            raw = json.loads(command)
                            test = ["CMD", *raw] if isinstance(raw, list) else None
                        else:
                            test = command
                    except ValueError:
                        test = None
                stage.health = compose_health(
                    {"test": test} if test is not None else None, HealthCheck(), file, location
                )
        elif instruction == "RUN" and stage is not None:
            stage.configuration_limits.append("dockerfile_configuration_mutation")
        elif instruction == "ADD" and stage is not None:
            stage.artifact_limits.append("dockerfile_copy_unresolved")
        elif instruction in {"ENTRYPOINT", "CMD"} and stage is not None:
            try:
                command = json.loads(value)
            except ValueError:
                command = None
            if instruction == "ENTRYPOINT":
                stage.entrypoint = launch_tokens(command)
                stage.command = None
            else:
                stage.command = launch_tokens(command)
        if alias is not None and stage is not None:
            stages[alias] = stage
    if stage is None:
        return DockerfileFacts((), ("dockerfile_no_from",))
    return DockerfileFacts(
        tuple(sorted(stage.environment.items())),
        tuple(
            sorted(
                set(stage.limits)
                | set(java_launch(stage.entrypoint, stage.command, stage.directory).limits)
            )
        ),
        stage.directory,
        stage.entrypoint,
        stage.command,
        tuple(stage.copies),
        tuple(sorted(set(stage.artifact_limits))),
        tuple(sorted(set(stage.configuration_limits))),
        stage.health,
    )
