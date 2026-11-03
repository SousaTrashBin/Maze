"""Declared Compose network membership and DNS names, scoped to one assembly."""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class ComposeNetwork:
    identity: str
    aliases: tuple[str, ...]


def network_membership(
    assembly: str, name: str, declaration: dict[str, Any], definitions: Any
) -> tuple[tuple[ComposeNetwork, ...], tuple[str, ...]]:
    if declaration.get("network_mode") is not None:
        return (), ("network_mode_unresolved",)
    raw = declaration.get("networks")
    if raw is None or raw == {} or raw == []:
        raw = {"default": None}
    if isinstance(raw, list):
        if not all(isinstance(n, str) for n in raw):
            raise ValueError("Compose network names must be strings")
        raw = dict.fromkeys(raw)
    if not isinstance(raw, dict):
        raise ValueError("Compose networks must be a mapping or list")
    if definitions is None:
        definitions = {}
    if not isinstance(definitions, dict):
        raise ValueError("Compose network definitions must be a mapping")
    networks = []
    limits = set()
    for key, options in raw.items():
        if not isinstance(key, str) or not key or "$" in key:
            limits.add("network_identity_unresolved")
            continue
        definition = definitions.get(key) or {}
        if not isinstance(definition, dict):
            raise ValueError("Invalid Compose network definition")
        if definition.get("driver", "bridge") not in {"bridge", "overlay"}:
            limits.add("network_driver_unresolved")
            continue
        network_name = definition.get("name", key)
        if not isinstance(network_name, str) or not network_name or "$" in network_name:
            limits.add("network_identity_unresolved")
            continue
        if options is None:
            options = {}
        if not isinstance(options, dict):
            raise ValueError("Invalid Compose network membership")
        aliases = options.get("aliases", [])
        if not isinstance(aliases, list):
            raise ValueError("Compose network aliases must be a list")
        known = {name}
        container_name = declaration.get("container_name")
        if isinstance(container_name, str) and container_name and "$" not in container_name:
            known.add(container_name)
        for alias in aliases:
            if isinstance(alias, str) and alias and "$" not in alias:
                known.add(alias)
            else:
                limits.add("network_alias_unresolved")
        networks.append(ComposeNetwork(assembly + "::" + network_name, tuple(sorted(known))))
    return tuple(networks), tuple(sorted(limits))
