"""Bounded conventional Compose overlays; unsupported merge semantics fail closed."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from yaml.nodes import Node

from orchestrator.core.discovery.compose_environment import interpolate, project_variables
from orchestrator.core.discovery.dockerfile import build_arguments

OVERRIDE_NAMES = frozenset(
    {
        "compose.override.yaml",
        "compose.override.yml",
        "docker-compose.override.yaml",
        "docker-compose.override.yml",
    }
)


@dataclass(frozen=True, slots=True)
class ComposeLayer:
    file: str
    text: str
    data: dict[str, Any]
    nodes: Node | None
    unresolved_fields: tuple[str, ...] = ()
    inputs: tuple[str, ...] = ()


def companion_files(root: Path, base: Path) -> tuple[Path, ...]:
    prefix = "docker-compose" if base.name.startswith("docker-compose") else "compose"
    companions = tuple(
        base.parent / f"{prefix}.override{suffix}"
        for suffix in (".yaml", ".yml")
        if (base.parent / f"{prefix}.override{suffix}").exists()
    )
    other = [
        base.parent / name for name in OVERRIDE_NAMES if not name.startswith(prefix + ".override")
    ]
    if len(companions) > 1 or not companions and any(path.exists() for path in other):
        raise ValueError("Ambiguous or unsupported conventional Compose override files")
    for path in companions:
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError("Compose override escapes source or contains symbolic links")
    return companions


def load_layers(root: Path, paths: tuple[Path, ...]) -> tuple[ComposeLayer, ...]:
    layers = []
    variables, inputs = project_variables(root, paths[0])
    for path in paths:
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError("Compose input escapes source or contains symbolic links")
        text = path.read_text(encoding="utf-8")
        try:
            data = yaml.safe_load(text)
            nodes = yaml.compose(text, Loader=yaml.SafeLoader)
        except yaml.YAMLError as exc:
            raise ValueError("Malformed Compose assembly input") from exc
        if not isinstance(data, dict):
            raise ValueError("Compose assembly input must be a mapping")
        unresolved: list[str] = []
        count = 0

        def project(
            value: Any, location: str, depth: int = 0, findings: list[str] = unresolved
        ) -> Any:
            nonlocal count
            count += 1
            if depth > 32 or count > 10000:
                raise ValueError("Compose deployment projection exceeds supported bounds")
            if isinstance(value, str):
                resolved = interpolate(value, variables)
                if resolved is None:
                    findings.append(location)
                    return "${MAZE_UNRESOLVED}"
                return resolved
            if isinstance(value, list):
                return [project(v, location + "." + str(i), depth + 1) for i, v in enumerate(value)]
            if isinstance(value, dict):
                return {k: project(v, location + "." + str(k), depth + 1) for k, v in value.items()}
            return value

        data = dict(data)
        for key in ("name", "networks", "volumes"):
            if key in data:
                data[key] = project(data[key], key)
        declarations = data.get("services", data)
        if isinstance(declarations, dict):
            declarations = dict(declarations)
            for name, declaration in declarations.items():
                if not isinstance(declaration, dict):
                    continue
                declaration = dict(declaration)
                for key in (
                    "build",
                    "image",
                    "volumes",
                    "ports",
                    "networks",
                    "hostname",
                    "container_name",
                    "profiles",
                    "network_mode",
                    "command",
                    "entrypoint",
                    "working_dir",
                    "healthcheck",
                ):
                    if key in declaration:
                        declaration[key] = project(declaration[key], str(name) + "." + key)
                declarations[name] = declaration
            if "services" in data:
                data["services"] = declarations
            else:
                data = declarations
        layers.append(
            ComposeLayer(
                path.relative_to(root).as_posix(), text, data, nodes, tuple(unresolved), inputs
            )
        )
    return tuple(layers)


def _environment(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        result = {}
        for item in value:
            key, separator, content = item.partition("=")
            result[key] = content if separator else None
        return result
    raise ValueError("Invalid Compose assembly environment")


def merge_layers(layers: tuple[ComposeLayer, ...]) -> dict[str, Any]:
    result = dict(layers[0].data)
    for layer in layers[1:]:
        if (
            set(layer.data) - {"services"}
            or not isinstance(result.get("services"), dict)
            or not isinstance(layer.data.get("services"), dict)
        ):
            raise ValueError("Unsupported Compose top-level override or legacy assembly")
        services = dict(result["services"])
        for name, declaration in layer.data["services"].items():
            base = services.get(name, {})
            if not isinstance(base, dict) or not isinstance(declaration, dict):
                raise ValueError("Invalid Compose service override")
            if "volumes" in declaration:
                raise ValueError("Compose volume overrides are not supported yet")
            if set(declaration) - {
                "image",
                "build",
                "environment",
                "env_file",
                "command",
                "entrypoint",
                "working_dir",
                "healthcheck",
                "restart",
                "profiles",
            }:
                raise ValueError("Unsupported Compose service override fields")
            merged = base | declaration
            if isinstance(base.get("healthcheck"), dict) and isinstance(
                declaration.get("healthcheck"), dict
            ):
                merged["healthcheck"] = base["healthcheck"] | declaration["healthcheck"]
            if "environment" in declaration:
                merged["environment"] = _environment(base.get("environment")) | _environment(
                    declaration["environment"]
                )
            if "build" in declaration and isinstance(declaration["build"], dict):
                original = base.get("build", {})
                if isinstance(original, str):
                    original = {"context": original}
                if not isinstance(original, dict):
                    raise ValueError("Invalid Compose build override")
                merged["build"] = original | declaration["build"]
                if "args" in declaration["build"]:
                    merged["build"]["args"] = build_arguments(
                        original.get("args")
                    ) | build_arguments(declaration["build"]["args"])
            for key in ("env_file", "profiles"):
                if key in declaration:
                    old, new = base.get(key), declaration[key]
                    old = [] if old is None else old if isinstance(old, list) else [old]
                    new = [] if new is None else new if isinstance(new, list) else [new]
                    merged[key] = old + new
            if "healthcheck" in declaration and isinstance(declaration["healthcheck"], dict):
                original = base.get("healthcheck") or {}
                if not isinstance(original, dict):
                    raise ValueError("Invalid Compose healthcheck override")
                merged["healthcheck"] = original | declaration["healthcheck"]
            services[name] = merged
        result["services"] = services
    return result
