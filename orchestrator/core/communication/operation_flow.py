"""Whether one request can traverse a service path, from source method and call facts.

A path A -> B -> C needs a call in A to an operation of B whose handler, following in-service
method calls (with interface/superclass dispatch), reaches a call to C. Missing facts make the
answer unknown, never "no flow".
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from orchestrator.core.discovery.services import owner

if TYPE_CHECKING:
    from orchestrator.core.application import ApplicationModel
    from orchestrator.core.communication.http import RestExtraction, RestOperation
    from orchestrator.core.communication.topology import ServiceCall
    from orchestrator.core.discovery.services import Service
    from orchestrator.core.energy.remote import RemoteCall
    from orchestrator.core.java.models import JavaEndpoint, JavaFacts, JavaSourceMethod


class Flow(StrEnum):
    FLOWS = "flows"
    NO_FLOW = "no_flow"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class FlowFacts:
    """The facts operation flow reads; an ApplicationModel provides the same attributes."""

    services: tuple[Service, ...]
    java: JavaFacts
    rest: RestExtraction
    provider_endpoints: tuple[JavaEndpoint, ...]
    calls: tuple[ServiceCall, ...] = ()
    # Energy-only message and gRPC bindings (orchestrator.core.energy.remote).
    remote: tuple[RemoteCall, ...] = ()


@dataclass(frozen=True, slots=True)
class FlowResult:
    flow: Flow
    witness: tuple[str, ...] = ()
    reason: str = ""


_VARIABLE = re.compile(r"^\{[^}]*\}$|^\$\{[^}]*\}$|^\*$")


def _segments(path: str) -> list[str]:
    return [segment for segment in path.split("?", 1)[0].split("/") if segment]


def path_matches(call: str, declared: str) -> bool:
    left, right = _segments(call), _segments(declared)
    return len(left) == len(right) and all(
        a == b or _VARIABLE.match(a) or _VARIABLE.match(b) for a, b in zip(left, right, strict=True)
    )


def path_specificity(call: str, declared: str) -> int:
    """How loosely a matching route fits the call; Spring routes to the most specific one.

    A literal call segment fits a literal route segment exactly and a variable one loosely. An
    unknown call segment fits a variable route segment, and fits a literal one only if its runtime
    value happens to equal that literal, which is assumed not to happen.
    """
    score = 0
    for a, b in zip(_segments(call), _segments(declared), strict=True):
        if _VARIABLE.match(a):
            score += 0 if _VARIABLE.match(b) else 2
        elif _VARIABLE.match(b):
            score += 1
    return score


class OperationFlow:
    def __init__(self, model: FlowFacts | ApplicationModel) -> None:
        self._model = model
        self._methods: dict[str, list[JavaSourceMethod]] = defaultdict(list)
        for method in model.java.source_methods:
            if (service := owner(method.file, model.services)) is not None and method.end_line:
                self._methods[service].append(method)
        self._operations: dict[tuple[str, str], list[RestOperation]] = defaultdict(list)
        for operation in model.rest.operations:
            if operation.destination:
                self._operations[operation.source, operation.destination].append(operation)
        self._sites: dict[tuple[str, str], set[tuple[str, int]]] = defaultdict(set)
        for call in model.calls:
            if call.destination:
                self._sites[call.source, call.destination].add(
                    (PurePosixPath(call.file).as_posix(), call.line)
                )
        self._endpoints: dict[str, list[JavaEndpoint]] = defaultdict(list)
        for endpoint in model.provider_endpoints:
            self._endpoints[endpoint.service].append(endpoint)
        # Callee key -> methods it may run: the declaration and overrides in subtypes.
        self._dispatch: dict[str, dict[str, list[JavaSourceMethod]]] = {}
        for service, methods in self._methods.items():
            by_key = self._dispatch[service] = defaultdict(list)
            for method in methods:
                by_key[method.key].append(method)
                for ancestor in method.supertypes:
                    by_key[f"{ancestor}#{method.name}/{method.parameter_count}"].append(method)

    def dispatch(self, service: str, callee: str) -> list[JavaSourceMethod]:
        return self._dispatch.get(service, {}).get(callee, [])

    def enclosing(self, service: str, file: str, line: int) -> JavaSourceMethod | None:
        candidates = [
            m
            for m in self._methods.get(service, ())
            if m.file == file and m.line <= line <= m.end_line
        ]
        return max(candidates, key=lambda m: m.line) if candidates else None

    def methods(self, service: str) -> list[JavaSourceMethod]:
        return self._methods.get(service, [])

    def model_attributes(self, service: str, declaring_type: str) -> list[JavaSourceMethod]:
        return [
            m
            for m in self._methods.get(service, ())
            if m.model_attribute and m.declaring_type == declaring_type
        ]

    def handler(self, service: str, endpoint: JavaEndpoint) -> JavaSourceMethod | None:
        return self.method_at(service, endpoint.file, endpoint.line)

    def method_at(self, service: str, file: str, line: int) -> JavaSourceMethod | None:
        if method := self.enclosing(service, file, line):
            return method
        # Handler lines may point at the annotation just above the method.
        following = [
            m
            for m in self._methods.get(service, ())
            if m.file == file and line < m.line <= line + 10
        ]
        return min(following, key=lambda m: m.line) if following else None

    def _reach(self, service: str, start: JavaSourceMethod) -> set[str]:
        reached, pending = {start.key}, [start]
        while pending:
            for callee in pending.pop().calls:
                for target in self.dispatch(service, callee):
                    if target.key not in reached:
                        reached.add(target.key)
                        pending.append(target)
        return reached

    def matching_endpoints(self, service: str, operation: RestOperation) -> list[JavaEndpoint]:
        path = operation.path
        if not path:
            return []
        scored = [
            (min(path_specificity(path, d) for d in e.paths if path_matches(path, d)), e)
            for e in self._endpoints.get(service, ())
            if (e.methods is None or operation.method in e.methods)
            and any(path_matches(path, declared) for declared in e.paths)
        ]
        best = min((score for score, _ in scored), default=0)
        return [e for score, e in scored if score == best]

    def handlers(self, service: str, operation: RestOperation) -> list[JavaSourceMethod] | None:
        if not operation.path or not self._methods.get(service):
            return None
        matches = self.matching_endpoints(service, operation)
        handlers = [self.handler(service, e) for e in matches]
        if not matches or any(h is None for h in handlers):
            return None
        return [h for h in handlers if h is not None]

    def check(self, path: tuple[str, ...]) -> FlowResult:
        reached: set[str] | None = None  # None: any method of the first service
        unknown = ""
        witness: list[str] = []
        for source, destination in zip(path[:-1], path[1:], strict=True):
            operations = self._operations.get((source, destination), [])
            located = {(o.file, o.line) for o in operations}
            usable: list[RestOperation] = []
            for site in sorted(self._sites.get((source, destination), set()) | located):
                method = self.enclosing(source, *site) if reached is not None else None
                if reached is not None and method is None:
                    unknown = (
                        unknown
                        or f"{source}: call at {site[0]}:{site[1]} has no enclosing method fact"
                    )
                    continue
                if reached is not None and method is not None and method.key not in reached:
                    continue
                matching = [o for o in operations if (o.file, o.line) == site]
                if not matching:
                    unknown = (
                        unknown
                        or f"{source} -> {destination}: call at {site[0]}:{site[1]} has no resolved operation"
                    )
                usable.extend(matching)
            if destination == path[-1]:
                if usable:
                    witness.append(
                        f"{usable[0].method} {usable[0].path} at {usable[0].file}:{usable[0].line}"
                    )
                    return FlowResult(Flow.FLOWS, tuple(witness))
                break
            next_reached: set[str] = set()
            for operation in usable:
                handlers = self.handlers(destination, operation)
                if handlers is None:
                    unknown = (
                        unknown
                        or f"{destination}: handler of {operation.method} {operation.path} is unresolved"
                    )
                    continue
                for handler in handlers:
                    keys = self._reach(destination, handler)
                    if not next_reached:
                        witness.append(
                            f"{operation.method} {operation.path} -> {destination} {handler.declaring_type}.{handler.name}"
                        )
                    next_reached |= keys
            if not next_reached:
                break
            reached = next_reached
        if unknown:
            return FlowResult(Flow.UNKNOWN, reason=unknown)
        return FlowResult(
            Flow.NO_FLOW, reason="No handler reached from the previous hop calls the next service."
        )
