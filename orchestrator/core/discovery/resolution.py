"""Resolve local service identities without guessing external destinations."""

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.discovery.compose import ComposeService, read_compose
from orchestrator.core.discovery.config import ABSENT_VALUE
from orchestrator.core.discovery.deployment import DestinationKind, GatewayRoute, current_context
from orchestrator.core.discovery.property_resolution import configuration_barrier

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
    if len(value) > 1048576:
        return "${MAZE_EXPANSION_LIMIT}"
    for _ in range(10):
        size = len(value)
        limited = False

        def replacement(match: re.Match[str]) -> str:
            nonlocal size, limited
            selected = config.get(match[1])
            if selected is not None and selected != ABSENT_VALUE:
                candidate = selected
            elif selected == ABSENT_VALUE or "maze.selected-context" not in config:
                candidate = match[2] if match[2] is not None else match[0]
            else:
                candidate = match[0]
            size += len(candidate) - len(match[0])
            if size > 1048576:
                limited = True
                return match[0]
            return candidate

        expanded = PROPERTY_PLACEHOLDER.sub(replacement, value)
        if limited:
            return "${MAZE_EXPANSION_LIMIT}"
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

    _network_bindings: dict[str, tuple[ComposeService, ...]] = field(
        default_factory=dict, init=False
    )
    _network_aliases: frozenset[str] = field(default=frozenset(), init=False)
    _unowned_bindings: tuple[ComposeService, ...] = field(default=(), init=False)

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

        from orchestrator.core.analysis.cache import current_cache

        cache = current_cache(self.cache)
        if cache is not None:
            bindings = read_compose(cache.target, cache=cache).services
            self._network_bindings = {
                root: tuple(s for s in bindings if s.root == root)
                for root in self.configs
                if any(s.root == root for s in bindings)
            }
            self._network_aliases = frozenset(
                alias for s in bindings for n in s.networks for alias in n.aliases
            )
            self._unowned_bindings = tuple(s for s in bindings if s.root is None)

    def _reachable(self, source: str, target: str, alias: str) -> bool:
        callers = self._network_bindings.get(source, ())
        destinations = self._network_bindings.get(target, ())
        if not callers and not destinations:
            return True
        if len(callers) != 1 or len(destinations) != 1:
            return False
        networks = {n.identity for n in callers[0].networks}
        if any(
            n.identity in networks and any(_stem(known) == _stem(alias) for known in n.aliases)
            for s in self._unowned_bindings
            for n in s.networks
        ):
            return False
        alias_known = any(_stem(known) == _stem(alias) for known in self._network_aliases)
        return any(
            n.identity in networks
            and (not alias_known or any(_stem(known) == _stem(alias) for known in n.aliases))
            for n in destinations[0].networks
        )

    def candidates(self, alias: str, source: str | None = None) -> frozenset[str]:
        """Return all matching owners; exact spelling cannot bypass a collision."""
        key = service_alias_key(alias)
        if source is None and any(
            _stem(known) == _stem(alias)
            for s in self._unowned_bindings
            for n in s.networks
            for known in n.aliases
        ):
            return frozenset()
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
        return frozenset(
            candidate
            for candidate in candidates
            if source is None or self._reachable(source, candidate, alias)
        )

    def resolve(self, source: str, value: str) -> str | None:
        config = self.configs[source]
        if configuration_barrier(config):
            return None
        value = expand(config, value)
        if "${" in value or "#{" in value:
            return None
        if "://" in value:
            try:
                parsed = urlsplit(value)
                if parsed.port is not None and not 1 <= parsed.port <= 65535:
                    return None
            except ValueError:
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
        candidates = self.candidates(host or "", source)
        return next(iter(candidates)) if len(candidates) == 1 else None

    def matching_routes(self, source: str, value: str) -> tuple[GatewayRoute, ...]:
        from orchestrator.core.analysis.cache import current_cache

        cache = current_cache(self.cache)
        context = current_context(cache.target, cache=cache) if cache else None
        if context is None:
            return ()
        parsed = urlsplit(value if "://" in value else "http://" + value)
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            return ()
        candidates = self.candidates(parsed.hostname or "", source)
        roots = {s.root for s in cache.java_services if s.name in candidates} if cache else set()
        gateway = next(iter(roots)) if len(roots) == 1 else None
        return context.matching_routes(parsed.geturl(), gateway)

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
