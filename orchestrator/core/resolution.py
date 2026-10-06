"""Resolve local service identities without guessing external destinations."""

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

PROPERTY_PLACEHOLDER = re.compile(r"\$\{([^}:]+)(?::([^}]*))?\}")
SERVICE_SUFFIX = re.compile(r"-(api|service|client)$")


@dataclass(slots=True)
class ServiceResolver:
    """Map known local names and unambiguous configuration values to services."""

    configs: dict[str, dict[str, str]]
    aliases: dict[str, set[str]] = field(default_factory=dict)
    blocked_aliases: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        for name, config in self.configs.items():
            for alias in {
                name,
                name.rsplit("/", 1)[-1],
                config.get("spring.application.name", name),
                config.get("quarkus.application.name", name),
            }:
                self.aliases.setdefault(alias.lower(), set()).add(name)

    def resolve(self, source: str, value: str) -> str | None:
        config = self.configs[source]
        for _ in range(10):
            expanded = PROPERTY_PLACEHOLDER.sub(
                lambda match: config.get(match[1], match[2] if match[2] is not None else match[0]),
                value,
            )
            if expanded == value:
                break
            value = expanded
        host = urlsplit(value).hostname if "://" in value else value.split("/")[0].split(":")[0]
        normalized_host = SERVICE_SUFFIX.sub("", (host or "").lower())
        if any(SERVICE_SUFFIX.sub("", alias) == normalized_host for alias in self.blocked_aliases):
            return None
        candidates = self.aliases.get((host or "").lower(), set())
        if not candidates and host and "." not in host and "$" not in host:
            normalized = SERVICE_SUFFIX.sub("", host.lower())
            candidates = {
                name
                for alias, names in self.aliases.items()
                if SERVICE_SUFFIX.sub("", alias) == normalized
                for name in names
            }
        return next(iter(candidates)) if len(candidates) == 1 else None
