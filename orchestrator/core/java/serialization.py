"""Dependency evidence for a bounded default Jackson model, not runtime proof."""

import re
from enum import StrEnum
from pathlib import Path

import xmltodict

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.discovery.config import read_config
from orchestrator.core.discovery.maven import load_project
from orchestrator.core.discovery.services import IGNORED, Service, discover_services, owner


class SerializerKind(StrEnum):
    JACKSON = "jackson"
    OTHER = "other"
    UNKNOWN = "unknown"
    UNSUPPORTED = "unsupported"


JACKSON_DEPENDENCIES = {
    ("org.springframework.boot", f"spring-boot-starter-{suffix}")
    for suffix in ("web", "webflux", "json")
} | {
    ("io.quarkus", artifact)
    for artifact in (
        "quarkus-rest-jackson",
        "quarkus-resteasy-reactive-jackson",
        "quarkus-resteasy-jackson",
        "quarkus-rest-client-jackson",
        "quarkus-rest-client-reactive-jackson",
        "quarkus-resteasy-client-jackson",
    )
}


def source_customizations(
    root: Path, service: Service, services: tuple[Service, ...]
) -> tuple[str, ...]:
    from orchestrator.core.communication.http import _COMMENTS

    evidence = []
    pattern = re.compile(
        r"\b(?:com\.fasterxml\.jackson\.databind\.ObjectMapper|io\.quarkus\.jackson\.ObjectMapperCustomizer|"
        r"org\.springframework\.boot\.autoconfigure\.jackson\.Jackson2ObjectMapperBuilderCustomizer)\b"
        r"|\bimport\s+(?:com\.fasterxml\.jackson\.databind|io\.quarkus\.jackson|org\.springframework\.boot\.autoconfigure\.jackson)\.\*\s*;"
        r"|@(?:[\w$.]+\.)?(?:ClientObjectMapper|RegisterProviders?|JsonView|CustomSerialization|CustomDeserialization)\b"
        r"|@(?:[\w$.]+\.)?(?:FeignClient|EnableFeignClients)\s*\([^)]*\b(?:configuration|defaultConfiguration)\s*="
    )
    for path in sorted((root / service.root).rglob("*.java")):
        relative = path.relative_to(root)
        if (
            any(
                part in IGNORED or part.startswith(".")
                for part in path.relative_to(root / service.root).parts
            )
            or owner(relative.as_posix(), services) != service.name
        ):
            continue
        code = _COMMENTS.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), path.read_text())
        for match in pattern.finditer(code):
            evidence.append(
                f"{relative.as_posix()}:{code.count(chr(10), 0, match.start()) + 1}: custom mapper/provider source is outside the default Jackson model"
            )
    return tuple(evidence)


def serializer_context(
    root: Path,
    service: Service,
    services: tuple[Service, ...] | None = None,
    *,
    cache: ExtractionCache | None = None,
) -> tuple[SerializerKind, tuple[str, ...]]:
    pom = root / service.root / "pom.xml"
    selection_limits = list(
        source_customizations(root, service, services or discover_services(root, cache=cache))
    )
    if not pom.is_file():
        return (SerializerKind.UNSUPPORTED if selection_limits else SerializerKind.UNKNOWN), (
            "No supported serializer dependency selection",
            *selection_limits,
        )
    project = load_project(pom, root=root)
    selected = pom
    seen: set[Path] = set()
    while selected.is_file() and selected.is_relative_to(root) and selected not in seen:
        seen.add(selected)
        document = xmltodict.parse(selected.read_bytes())["project"]
        if document.get("profiles") or "exclusions" in selected.read_text():
            selection_limits.append(
                f"{selected.relative_to(root)}: profiled/excluded dependency selection is unresolved"
            )
        parent = document.get("parent") or {}
        relative = parent.get("relativePath", "../pom.xml") if parent else ""
        if not relative:
            break
        selected = (selected.parent / relative).resolve()
        if selected.is_dir():
            selected /= "pom.xml"
    for key in read_config(root / service.root, cache=cache):
        if "jackson" in key.lower() or "preferred-json-mapper" in key.lower():
            selection_limits.append(
                f"{service.root}: serializer configuration {key} requires a separate model"
            )
    dependencies = tuple(d for d in project.dependencies if d.scope in {"compile", "runtime"})
    evidence = tuple(
        f"{pom.relative_to(root).as_posix()}: {d.group_id}:{d.artifact_id}:{d.version or 'version unresolved'}"
        for d in dependencies
        if d.coordinates in JACKSON_DEPENDENCIES
        or "jsonb" in d.artifact_id
        or d.group_id in {"com.google.code.gson", "org.eclipse", "org.eclipse.yasson"}
    )
    jackson = any(d.coordinates in JACKSON_DEPENDENCIES for d in dependencies)
    other = any(
        "jsonb" in d.artifact_id or d.group_id in {"com.google.code.gson", "org.eclipse.yasson"}
        for d in dependencies
    )
    if jackson and not other:
        if selection_limits:
            return SerializerKind.UNSUPPORTED, (*evidence, *selection_limits)
        return SerializerKind.JACKSON, (
            *evidence,
            "Supported default Jackson dependency model; runtime selection is not proved",
        )
    if selection_limits or jackson and other:
        return SerializerKind.UNSUPPORTED, (*evidence, *selection_limits)
    return (
        SerializerKind.OTHER if other and not jackson else SerializerKind.UNKNOWN
    ), evidence or ("Serializer dependency selection is unresolved",)
