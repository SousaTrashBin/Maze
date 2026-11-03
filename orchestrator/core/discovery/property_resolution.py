"""Private property values with bounded dependency resolution and redacted provenance."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum


class ResolutionStatus(StrEnum):
    ESTABLISHED = "established"
    UNRESOLVED = "unresolved"
    ABSENT = "absent"


@dataclass(frozen=True, slots=True)
class ResolvedProperty:
    key: str
    value: str | None = field(repr=False)
    status: ResolutionStatus
    dependencies: tuple[str, ...] = ()
    origins: tuple[str, ...] = ()
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class ResolvedConfiguration:
    properties: tuple[ResolvedProperty, ...]
    unknown_sources: bool = False

    def mapping(self) -> dict[str, str]:
        result = {
            p.key: "\0MAZE_ABSENT"
            if p.status is ResolutionStatus.ABSENT
            else p.value
            if p.value is not None
            else "${MAZE_UNRESOLVED}"
            for p in self.properties
        }
        result["maze.selected-context"] = "true"
        result["maze.property-resolution"] = "true"
        if self.unknown_sources or any(
            p.status is ResolutionStatus.UNRESOLVED for p in self.properties
        ):
            result["maze.partial-config"] = "true"
        if self.unknown_sources:
            result["maze.unknown-configuration-source"] = "true"
        return result


@dataclass(frozen=True, slots=True)
class PropertyDiagnostic:
    key: str
    status: ResolutionStatus
    dependencies: tuple[str, ...]
    origins: tuple[str, ...]
    reason: str | None


@dataclass(frozen=True, slots=True)
class ConfigurationDiagnostic:
    application: str
    properties: tuple[PropertyDiagnostic, ...]
    unknown_sources: bool


def configuration_diagnostic(
    application: str, result: ResolvedConfiguration
) -> ConfigurationDiagnostic:
    return ConfigurationDiagnostic(
        application,
        tuple(
            PropertyDiagnostic(p.key, p.status, p.dependencies, p.origins, p.reason)
            for p in result.properties
        ),
        result.unknown_sources,
    )


def configuration_barrier(config: dict[str, str]) -> bool:
    return "maze.unsupported-config" in config and "maze.property-resolution" not in config


def property_value(config: dict[str, str], key: str, default: str = "/") -> str:
    if key in config:
        return config[key]
    return "${MAZE_UNRESOLVED}" if "maze.unknown-configuration-source" in config else default


def resolve_properties(
    values: Mapping[str, str | None],
    *,
    unknown_sources: bool = False,
    missing_is_absent: bool = True,
    origins: dict[str, tuple[str, ...]] | None = None,
) -> ResolvedConfiguration:
    if len(values) > 10000:
        raise ValueError("Configuration exceeds supported property count")
    resolved: dict[str, ResolvedProperty] = {}

    def value_for(key: str, chain: tuple[str, ...]) -> ResolvedProperty:
        if key in resolved:
            return resolved[key]
        if key in chain or len(chain) >= 32:
            return ResolvedProperty(
                key, None, ResolutionStatus.UNRESOLVED, reason="property_cycle_or_depth"
            )
        value = values.get(key)
        dependencies: set[str] = set()
        reason = None

        def expand(text: str, depth: int = 0) -> str | None:
            nonlocal reason
            if depth > 32 or len(text) > 1048576:
                reason = "property_expansion_limit"
                return None
            result = []
            size = 0
            cursor = 0
            while cursor < len(text):
                start = text.find("${", cursor)
                if start < 0:
                    result.append(text[cursor:])
                    size += len(text) - cursor
                    break
                result.append(text[cursor:start])
                size += start - cursor
                end, nesting = start + 2, 1
                while end < len(text) and nesting:
                    nesting += (text[end] == "{") - (text[end] == "}")
                    end += 1
                if nesting:
                    reason = "property_expression_unsupported"
                    return None
                reference, separator, fallback = text[start + 2 : end - 1].partition(":")
                dependencies.add(reference)
                if reference in values:
                    selected = value_for(reference, (*chain, key))
                    replacement = (
                        expand(fallback, depth + 1)
                        if selected.status is ResolutionStatus.ABSENT and separator
                        else selected.value
                    )
                    reason = reason or selected.reason
                elif separator and not unknown_sources and missing_is_absent:
                    replacement = expand(fallback, depth + 1)
                else:
                    replacement = None
                    reason = "property_source_unresolved" if unknown_sources else "property_missing"
                if replacement is None:
                    return None
                result.append(replacement)
                size += len(replacement)
                if size > 1048576:
                    reason = "property_expansion_limit"
                    return None
                cursor = end
            return "".join(result) if size <= 1048576 else None

        absent = value == "\0MAZE_ABSENT"
        expanded = expand(value) if value is not None and not absent else None
        if expanded is not None and ("#{" in expanded or "${" in expanded):
            expanded, reason = None, "property_expression_unsupported"
        result = ResolvedProperty(
            key,
            expanded,
            ResolutionStatus.ABSENT
            if absent
            else ResolutionStatus.ESTABLISHED
            if expanded is not None
            else ResolutionStatus.UNRESOLVED,
            tuple(sorted(dependencies)),
            (origins or {}).get(key, ()),
            reason or ("property_source_unresolved" if value is None else None),
        )
        resolved[key] = result
        return result

    for key in values:
        value_for(key, ())
    return ResolvedConfiguration(tuple(resolved[key] for key in sorted(values)), unknown_sources)
