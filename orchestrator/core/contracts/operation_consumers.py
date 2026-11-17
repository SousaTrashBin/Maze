"""Bounded source-operation context, never reachability or field-use evidence."""

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from orchestrator.core.communication.http import RestOperation
from orchestrator.core.contracts.openapi_schema import effective_operation_paths, resolve_schema
from orchestrator.core.java.models import JavaResponseKind

_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE"})
_PARAMETER = re.compile(r"\{[A-Za-z_][A-Za-z0-9_]*\}")


def _canonical(path: str) -> str | None:
    if (
        not path.startswith("/")
        or "//" in path
        or any(c in path for c in "?#%\\*$")
        or any(c.isspace() or ord(c) < 32 for c in path)
        or any(p in {".", ".."} for p in path.split("/"))
    ):
        return None
    parameters = [p for p in path.split("/") if _PARAMETER.fullmatch(p)]
    if len(set(parameters)) != len(parameters):
        return None
    canonical = "/".join("{}" if _PARAMETER.fullmatch(p) else p for p in path.split("/"))
    return None if any(c in canonical.replace("{}", "") for c in "{}") else canonical


@dataclass(frozen=True, slots=True)
class OperationConsumer:
    service: str
    file: str
    line: int
    column: int
    kind: JavaResponseKind
    owner: str
    method: str
    path: str

    def describe(self) -> str:
        evidence = (
            "source call site"
            if self.kind is JavaResponseKind.CALL
            else "source operation declaration"
        )
        return (
            f"{self.service}: {self.file}:{self.line}:{self.column} "
            f"({evidence}; {self.owner} {self.method} {self.path}; reachability unknown)"
        )


@dataclass(frozen=True, slots=True)
class _ContractRoute:
    declared: str
    effective: str
    canonical: str


def _routes(document: dict[str, Any], method: str) -> tuple[_ContractRoute, ...] | None:
    paths = document.get("paths")
    if not isinstance(paths, dict):
        return None
    result = []
    for name, value in paths.items():
        if not isinstance(name, str) or _canonical(name) is None:
            return None
        item = resolve_schema(value, document)
        if item is None:
            return None
        if method.lower() not in item:
            continue
        operation = resolve_schema(item[method.lower()], document)
        if operation is None:
            return None
        servers = operation.get("servers", item.get("servers", document.get("servers", [])))
        if not isinstance(servers, list) or len(servers) > 1:
            return None
        for server in servers:
            url = server.get("url") if isinstance(server, dict) else None
            if (
                not isinstance(url, str)
                or not url
                or any(c in url for c in "{}\\")
                or any(c.isspace() or ord(c) < 32 for c in url)
            ):
                return None
            try:
                parsed = urlsplit(url)
                # RestOperation retains selected contract ownership/path, not
                # authority correspondence. Never equate a document host with
                # a resolved service name or silently discard its authority.
                if parsed.scheme or parsed.netloc:
                    return None
                if (
                    parsed.scheme
                    and (parsed.scheme not in {"http", "https"} or not parsed.hostname)
                    or not parsed.scheme
                    and (parsed.netloc or not url.startswith("/"))
                    or parsed.query
                    or parsed.fragment
                    or parsed.username is not None
                    or parsed.password is not None
                ):
                    return None
            except ValueError:
                return None
        effective, unknown = effective_operation_paths(document, name, item, operation)
        if unknown or len(effective) != 1:
            return None
        path = next(iter(effective))
        canonical = _canonical(path)
        if canonical is None:
            return None
        result.append(_ContractRoute(name, path, canonical))
    return tuple(result)


def _overlap(left: str, right: str) -> bool:
    a, b = left.split("/"), right.split("/")
    return len(a) == len(b) and all(x == y or "{}" in {x, y} for x, y in zip(a, b, strict=True))


def operation_consumers(
    service: str,
    method: str,
    path: str,
    operations: tuple[RestOperation, ...],
    *,
    document: dict[str, Any] | None = None,
    current_document: dict[str, Any] | None = None,
) -> tuple[OperationConsumer, ...]:
    if method.upper() not in _METHODS:
        return ()
    routes: tuple[_ContractRoute, ...] = ()
    selected: _ContractRoute | None = None
    if document is not None:
        inventory = _routes(document, method)
        if inventory is None:
            return ()
        routes = inventory
        selected = next((r for r in routes if r.declared == path), None)
        if selected is None:
            return ()
        path = selected.effective
        if current_document is not None:
            current_routes = _routes(current_document, method)
            if current_routes is None:
                return ()
            # Retained identities are not competitors. New/changed routes are;
            # candidate source belongs to the current checkout, not the baseline.
            routes = tuple(dict.fromkeys((*routes, *current_routes)))
    canonical = _canonical(path)
    if canonical is None:
        return ()
    pattern = re.compile("^" + re.escape(canonical).replace(r"\{\}", "[^/]+") + "$")
    matches: set[OperationConsumer] = set()
    for call in operations:
        if call.method_only:
            continue
        owner = call.contract_owner if call.contract_owner is not None else call.destination
        effective = call.contract_path if call.contract_owner is not None else call.path
        candidate = _canonical(effective) if effective is not None else None
        if (
            owner != service
            or call.method.upper() != method.upper()
            or call.contract_coverage_reason is not None
            or effective is None
            or candidate is None
            or call.response_kind is JavaResponseKind.CALL
            and "{}" in candidate
        ):
            continue
        if document is not None and [r for r in routes if _overlap(candidate, r.canonical)] != [
            selected
        ]:
            continue
        if candidate == canonical or (
            "{" not in effective and "}" not in effective and pattern.fullmatch(effective)
        ):
            matches.add(
                OperationConsumer(
                    call.source,
                    call.file,
                    call.line,
                    call.column,
                    call.response_kind,
                    service,
                    method.upper(),
                    effective,
                )
            )
    return tuple(
        sorted(
            matches,
            key=lambda v: (
                v.service,
                v.file,
                v.line,
                v.column,
                v.kind.value,
                v.owner,
                v.method,
                v.path,
            ),
        )
    )
