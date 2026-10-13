"""Resolve local service identities without guessing external destinations."""

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.discovery.config import ABSENT_VALUE
from orchestrator.core.discovery.deployment import DestinationKind, current_context

PROPERTY_PLACEHOLDER = re.compile(r"\$\{([^{}:]+)(?::([^{}]*))?\}")
SERVICE_SUFFIX = re.compile(r"(?<=[a-z0-9])(?:api|service|client)$")


def service_alias_key(value: str) -> str:
    """Normalize local-name spelling only; preserve domains, paths and expressions."""
    if re.fullmatch(r"[A-Za-z0-9_-]+", value):
        return value.lower().replace("_", "").replace("-", "")
    return value.lower()


def _stem(value: str) -> str:
    # URL hosts lose their original case. Strip suffixes after the shared spelling
    # normalization so bare aliases and hosts use the same fallback and block list.
    return SERVICE_SUFFIX.sub("", service_alias_key(value))


def expand(config: dict[str, str], value: str) -> str:
    """Bounded expansion shared by service and REST extraction."""
    if value == ABSENT_VALUE:
        return "${MAZE_ABSENT}"
    for _ in range(10):

        def replacement(match: re.Match[str]) -> str:
            selected = config.get(match[1])
            if selected is not None and selected != ABSENT_VALUE:
                return selected
            if selected == ABSENT_VALUE or "maze.selected-context" not in config:
                return match[2] if match[2] is not None else match[0]
            return match[0]

        expanded = PROPERTY_PLACEHOLDER.sub(replacement, value)
        if expanded == value:
            break
        value = expanded
    return value


@dataclass(slots=True)
class ServiceResolver:
    """Map known local names and unambiguous configuration values to services."""

    configs: dict[str, dict[str, str]]
    aliases: dict[str, set[str]] = field(default_factory=dict)
    blocked_aliases: frozenset[str] = frozenset()
    cache: ExtractionCache | None = field(default=None, kw_only=True)
    _suffix_aliases: dict[str, set[str]] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        original = self.aliases
        self.aliases = {}
        for alias, names in original.items():
            self._suffix_aliases.setdefault(_stem(alias), set()).update(names)
            self.aliases.setdefault(service_alias_key(alias), set()).update(names)
        for name, config in self.configs.items():
            for alias in {
                name,
                name.rsplit("/", 1)[-1],
                config.get("spring.application.name", name),
                config.get("quarkus.application.name", name),
            }:
                self.aliases.setdefault(service_alias_key(alias), set()).add(name)
                self._suffix_aliases.setdefault(_stem(alias), set()).add(name)

    def candidates(self, alias: str) -> frozenset[str]:
        """Return all matching owners; exact spelling cannot bypass a collision."""
        key = service_alias_key(alias)
        if (
            not key
            or any(symbol in alias for symbol in ("$", "{", "}"))
            or any(
                service_alias_key(blocked) == key or _stem(blocked) == _stem(alias)
                for blocked in self.blocked_aliases
            )
        ):
            return frozenset()
        candidates = self.aliases.get(key, set())
        if not candidates and re.fullmatch(r"[A-Za-z0-9_-]+", alias):
            # Suffix matching is a fallback only. Explicit normalized aliases win.
            stem = _stem(alias)
            candidates = set()
            for known, names in self._suffix_aliases.items():
                if known == stem:
                    candidates.update(names)
        return frozenset(candidates)

    def resolve(self, source: str, value: str) -> str | None:
        config = self.configs[source]
        if "maze.unsupported-config" in config:
            return None
        value = expand(config, value)
        if "${" in value or "#{" in value:
            return None
        from orchestrator.core.analysis.cache import current_cache

        cache = current_cache(self.cache)
        context = (
            current_context(cache.target, cache=cache)
            if cache and "maze.selected-context" in config
            else None
        )
        if context is not None and "://" in value:
            parsed = urlsplit(value)
            matching = context.matching_routes(value)
            if matching:
                destinations = {r.destination for r in matching}
                root = next(iter(destinations)) if len(destinations) == 1 else None
                owners = (
                    frozenset(s.name for s in cache.java_services if s.root == root)
                    if cache
                    else frozenset()
                )
                return next(iter(owners)) if len(owners) == 1 else None
            # A known gateway host cannot be aliased to an arbitrary local service.
            if any(urlsplit(r.prefix).hostname == parsed.hostname for r in context.routes):
                return None
        host = urlsplit(value).hostname if "://" in value else value.split("/")[0].split(":")[0]
        candidates = self.candidates(host or "")
        return next(iter(candidates)) if len(candidates) == 1 else None

    def destination_kind(self, source: str, value: str, destination: str | None) -> DestinationKind:
        if destination is not None:
            return DestinationKind.INTERNAL
        from orchestrator.core.analysis.cache import current_cache

        cache = current_cache(self.cache)
        context = (
            current_context(cache.target, cache=cache)
            if cache and "maze.selected-context" in self.configs[source]
            else None
        )
        value = expand(self.configs[source], value)
        if context is not None and not any(c in value for c in "${}"):
            routes = context.matching_routes(value)
            if routes and all(r.destination is None for r in routes):
                return DestinationKind.EXTERNAL
        return DestinationKind.UNKNOWN
