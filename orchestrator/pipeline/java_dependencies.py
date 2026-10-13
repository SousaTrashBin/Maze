"""Explicit dependency preparation selection; Maven/Gradle are never run by validators."""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from orchestrator.core.discovery.services import Service
from orchestrator.core.java.inputs import (
    JavaAnalysisInputs,
    JavaDependencyArtifact,
    JavaResolutionContext,
    JavaResolutionState,
    input_identity,
    source_inputs,
    validate_dependencies,
    verify_inputs,
)


def strings(value: Any, label: str) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or not all(isinstance(v, str) and v.strip() for v in value)
        or len(set(value)) != len(value)
    ):
        raise ValueError(f"Java {label} must be a list of unique nonempty strings")
    return tuple(value)


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate Java dependency manifest key: {key}")
        result[key] = value
    return result


def select_java_inputs(
    root: Path, services: tuple[Service, ...], manifest_path: Path | None = None
) -> tuple[JavaAnalysisInputs, ...]:
    """Snapshot supplied classpaths without claiming effective build resolution."""
    inputs = source_inputs(root, services)
    if manifest_path is None:
        return inputs
    # Preserve symlink checks before resolving the supplied manifest path.
    manifest_path = manifest_path.absolute()
    if not manifest_path.is_relative_to(root):
        raise ValueError("Java dependency manifest must be inside the source checkout")
    manifest = input_identity(root, manifest_path.relative_to(root).as_posix())
    value = json.loads(manifest_path.read_text(), object_pairs_hook=unique_object)
    if (
        not isinstance(value, dict)
        or set(value) != {"schema_version", "services"}
        or type(value["schema_version"]) is not int
        or value["schema_version"] != 1
        or not isinstance(value["services"], dict)
        or not value["services"]
        or not set(value["services"]).issubset(i.service for i in inputs)
    ):
        raise ValueError("Expected Java dependency schema 1 and discovered service mappings")
    result = []
    for source in inputs:
        if source.service not in value["services"]:
            result.append(source)
            continue
        config = value["services"][source.service]
        if not isinstance(config, dict) or set(config) != {"dependencies", "resolution"}:
            raise ValueError("Java service inputs require dependencies and resolution")
        rows = config["dependencies"]
        if not isinstance(rows, list):
            raise ValueError("Java dependencies must be an ordered list")
        dependencies = []
        for row in rows:
            if (
                not isinstance(row, dict)
                or set(row) != {"path", "sha256", "coordinate"}
                or not all(isinstance(v, str) and v.strip() for v in row.values())
            ):
                raise ValueError("Each Java dependency requires path, sha256 and coordinate")
            dependencies.append(JavaDependencyArtifact(**row))
        context = config["resolution"]
        if (
            not isinstance(context, dict)
            or set(context)
            != {
                "state",
                "scope",
                "profiles",
                "tool",
                "tool_version",
                "plugin",
                "plugin_version",
                "preparation",
                "detail",
                "build_inputs",
            }
            or not isinstance(context["state"], str)
            or context["state"] not in {"supplied", "partial"}
            or not isinstance(context["scope"], str)
            or context["scope"] not in {"compile", "runtime"}
            or not all(
                isinstance(context[k], str) and context[k].strip()
                for k in (
                    "tool",
                    "tool_version",
                    "plugin",
                    "plugin_version",
                    "preparation",
                    "detail",
                )
            )
        ):
            raise ValueError("Invalid Java dependency resolution provenance")
        resolution = JavaResolutionContext(
            **{
                **context,
                "state": JavaResolutionState(context["state"]),
                "profiles": strings(context["profiles"], "profiles"),
                "build_inputs": tuple(
                    input_identity(root, p)
                    for p in strings(context["build_inputs"], "build inputs")
                ),
            }
        )
        selected = replace(
            source, dependencies=tuple(dependencies), resolution=resolution, manifest=manifest
        )
        validate_dependencies(root, selected)
        result.append(selected)
    return tuple(result)


def verify_java_inputs(
    root: Path, inputs: tuple[JavaAnalysisInputs, ...], services: tuple[Service, ...]
) -> None:
    verify_inputs(root, inputs, services)
    manifests = {i.manifest.path for i in inputs if i.manifest is not None}
    if len(manifests) > 1:
        raise ValueError("Java preparation has inconsistent manifests")
    manifest = root / next(iter(manifests)) if manifests else None
    if select_java_inputs(root, services, manifest) != inputs:
        raise ValueError(
            "Prepared Java classpaths disagree with input selection; rerun preparation"
        )
