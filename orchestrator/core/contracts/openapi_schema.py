"""Shared OpenAPI boundary types and bounded literal schema/route resolution."""

from enum import StrEnum
from typing import Any
from urllib.parse import urlsplit


class SchemaDirection(StrEnum):
    REQUEST = "request"
    RESPONSE = "response"


def resolve_schema(value: Any, spec: dict[str, Any]) -> dict[str, Any] | None:
    visited: set[str] = set()
    while isinstance(value, dict) and "$ref" in value:
        reference = value["$ref"]
        if not isinstance(reference, str) or not reference.startswith("#/") or reference in visited:
            return None
        visited.add(reference)
        value = spec
        for part in reference[2:].split("/"):
            value = (
                value.get(part.replace("~1", "/").replace("~0", "~"))
                if isinstance(value, dict)
                else None
            )
    return value if isinstance(value, dict) else None


def effective_operation_paths(
    spec: dict[str, Any], name: str, item: dict[str, Any], operation: dict[str, Any] | None
) -> tuple[set[str], bool]:
    """Resolve literal server bases without interpreting deployment transformations."""
    unresolved = False
    servers = (operation or {}).get("servers", item.get("servers", spec.get("servers")))
    if servers is None or servers == []:
        servers = [{"url": "/"}]
    if not isinstance(servers, list):
        return set(), True
    effective_paths: set[str] = set()
    for server in servers:
        url = server.get("url") if isinstance(server, dict) else None
        if not isinstance(url, str) or "{" in url or "}" in url:
            unresolved = True
            continue
        try:
            parsed = urlsplit(url)
        except ValueError:
            unresolved = True
            continue
        if parsed.query or parsed.fragment:
            unresolved = True
            continue
        effective = parsed.path.rstrip("/") + name
        effective_paths.add(effective)
    return effective_paths, unresolved
