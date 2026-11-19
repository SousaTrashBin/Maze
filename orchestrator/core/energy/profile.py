"""What one request to an entry endpoint makes each service do, from source facts alone.

A profile counts, per service, requests received per endpoint, data accesses and executed
statements, following in-service calls (with interface/superclass dispatch) and matched remote
calls with their call multiplicities. Calls inside loops carry a symbolic per-iteration factor
``n``, so every count is a polynomial in ``n``. Missing facts become coverage issues, never zeros.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field

from orchestrator.core.communication.http import RestOperation
from orchestrator.core.communication.operation_flow import FlowFacts, OperationFlow, path_matches
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.energy.remote import RemoteCall
from orchestrator.core.evidence import EvidenceOrigin
from orchestrator.core.java.models import JavaEndpoint, JavaSourceMethod

# Degree of n -> coefficient; {0: 2, 1: 1} is 2 + n.
type Count = Counter[int]

ONE: Count = Counter({0: 1})
PER_ITERATION: Count = Counter({1: 1})
# shortcut: a profile stops after this many method visits; memoize subtrees if real apps hit it.
VISIT_BUDGET = 50_000


def times(left: Count, right: Count) -> Count:
    product: Count = Counter()
    for a, x in left.items():
        for b, y in right.items():
            product[a + b] += x * y
    return Counter({d: c for d, c in product.items() if c})


def minus(left: Count, right: Count) -> Count:
    return Counter({d: c for d in left.keys() | right.keys() if (c := left[d] - right[d])})


def render(count: Count) -> str:
    """Signed polynomial text, e.g. "+1", "-2n", "+1 + 3n^2"."""
    terms = []
    for degree in sorted(count):
        coefficient = count[degree]
        variable = "" if degree == 0 else "n" if degree == 1 else f"n^{degree}"
        magnitude = str(abs(coefficient)) if abs(coefficient) != 1 or not variable else ""
        terms.append(("+" if coefficient > 0 else "-") + magnitude + variable)
    return " ".join(terms) or "0"


def rises(count: Count) -> bool:
    """The highest-degree term decides the sign for large n."""
    return bool(count) and count[max(count)] > 0


@dataclass(slots=True)
class Demand:
    requests: defaultdict[str, Count] = field(default_factory=lambda: defaultdict(Counter))
    data_accesses: Count = field(default_factory=Counter)
    work: Count = field(default_factory=Counter)


@dataclass(frozen=True, slots=True)
class OperationProfile:
    service: str
    method: str
    path: str
    file: str
    line: int
    demand: dict[str, Demand]
    coverage: tuple[CoverageIssue, ...]

    @property
    def entry(self) -> tuple[str, str, str]:
        return self.service, self.method, self.path


def _matched_path(operation: RestOperation, endpoint: JavaEndpoint) -> str:
    return next((p for p in endpoint.paths if path_matches(operation.path or "", p)), "?")


class _Walk:
    def __init__(self, flow: OperationFlow, facts: FlowFacts) -> None:
        self.flow = flow
        # Statement loops plus calls an iterating lambda runs per element.
        repeated = (*facts.java.loops, *facts.java.iterations)
        self.loops = {(loop.file, loop.line, loop.column) for loop in repeated}
        self.loop_lines = {(loop.file, loop.line, loop.name) for loop in repeated}
        # Remote calls and data accesses owned by their innermost enclosing method.
        self.operations: dict[tuple[str, str], list[RestOperation]] = defaultdict(list)
        for operation in facts.rest.operations:
            if method := flow.enclosing(operation.source, operation.file, operation.line):
                self.operations[operation.source, method.key].append(operation)
        self.remote: dict[tuple[str, str], list[RemoteCall]] = defaultdict(list)
        for call in facts.remote:
            if method := flow.enclosing(call.source, call.file, call.line):
                self.remote[call.source, method.key].append(call)
        # Every (service, method) any profile visited, for inventory audits.
        self.reached: set[tuple[str, str]] = set()
        self.accesses: dict[tuple[str, str], list[tuple[str, int, int]]] = defaultdict(list)
        for access in facts.java.data_access:
            if method := flow.enclosing(access.service, access.file, access.line):
                self.accesses[access.service, method.key].append(
                    (access.file, access.line, access.column)
                )

    def _looped_operation(self, operation: RestOperation) -> bool:
        if operation.column:
            return (operation.file, operation.line, operation.column) in self.loops
        return (operation.file, operation.line, operation.call_name) in self.loop_lines

    def _bodyless(self, service: str, method: JavaSourceMethod) -> bool:
        key = (service, method.key)
        return not (method.statements or method.calls or self.operations[key] or self.accesses[key])

    def profile(
        self, service: str, endpoint: JavaEndpoint, verb: str, path: str
    ) -> OperationProfile:
        self.demand: dict[str, Demand] = defaultdict(Demand)
        self.coverage: dict[tuple[str, int, str], CoverageIssue] = {}
        self.budget = VISIT_BUDGET
        self.demand[service].requests[f"{verb} {path}"] += ONE
        handler = self.flow.handler(service, endpoint)
        if endpoint.origin is EvidenceOrigin.FRAMEWORK_CONVENTION:
            # Spring Data REST serves the request from the repository itself: one data access.
            self.demand[service].data_accesses.update(ONE)
        elif handler is None:
            self._gap(
                CoverageReason.UNSUPPORTED_SOURCE,
                endpoint.file,
                endpoint.line,
                f"{service}: handler method of {verb} {path} has no source method fact",
            )
        else:
            # Spring MVC runs the controller's @ModelAttribute methods before this handler.
            for prepare in self.flow.model_attributes(service, handler.declaring_type):
                self._visit(service, prepare, ONE, frozenset({(service, prepare.key)}))
            self._visit(service, handler, ONE, frozenset({(service, handler.key)}))
        return OperationProfile(
            service,
            verb,
            path,
            endpoint.file,
            endpoint.line,
            dict(self.demand),
            tuple(self.coverage.values()),
        )

    def _gap(self, reason: CoverageReason, file: str, line: int, detail: str) -> None:
        self.coverage.setdefault((file, line, detail), CoverageIssue(reason, file, line, detail))

    def _enter(
        self,
        service: str,
        caller: JavaSourceMethod,
        targets: list[JavaSourceMethod],
        amount: Count,
        stack: frozenset[tuple[str, str]],
    ) -> None:
        for target in targets:
            if (service, target.key) in stack:
                self._gap(
                    CoverageReason.UNSUPPORTED,
                    caller.file,
                    caller.line,
                    f"{service}: recursion through {target.key} is cut; repeated work is unbounded",
                )
            else:
                self._visit(service, target, amount, stack | {(service, target.key)})

    def _visit(
        self,
        service: str,
        method: JavaSourceMethod,
        multiplicity: Count,
        stack: frozenset[tuple[str, str]],
    ) -> None:
        self.budget -= 1
        if self.budget < 0:
            if self.budget == -1:
                self._gap(
                    CoverageReason.UNSUPPORTED,
                    method.file,
                    method.line,
                    f"profile stopped after {VISIT_BUDGET} method visits",
                )
            return
        self.reached.add((service, method.key))
        demand = self.demand[service]
        demand.work.update(times(multiplicity, Counter({0: method.statements})))
        looped = Counter(method.loop_calls)
        for callee, count in Counter(method.calls).items():
            targets = [
                t for t in self.flow.dispatch(service, callee) if not self._bodyless(service, t)
            ]
            if len(targets) > 1:
                self._gap(
                    CoverageReason.AMBIGUOUS_SERVICE,
                    method.file,
                    method.line,
                    f"{service}: {callee} dispatches to {len(targets)} implementations; all are counted",
                )
            per_call = Counter({0: count - looped[callee], 1: looped[callee]})
            self._enter(service, method, targets, times(multiplicity, per_call), stack)
        for site in self.accesses[service, method.key]:
            demand.data_accesses.update(
                times(multiplicity, PER_ITERATION if site in self.loops else ONE)
            )
        for operation in self.operations[service, method.key]:
            amount = times(
                multiplicity, PER_ITERATION if self._looped_operation(operation) else ONE
            )
            destination = operation.destination
            if destination is None:
                self._gap(
                    CoverageReason.DYNAMIC_DESTINATION,
                    operation.file,
                    operation.line,
                    f"{service}: {operation.method} call has no resolved destination service",
                )
                continue
            endpoints = self.flow.matching_endpoints(destination, operation)
            label = _matched_path(operation, endpoints[0]) if endpoints else operation.path
            self.demand[destination].requests[f"{operation.method} {label}"].update(amount)
            handlers = self.flow.handlers(destination, operation)
            if handlers is None:
                self._gap(
                    CoverageReason.UNSUPPORTED_SOURCE,
                    operation.file,
                    operation.line,
                    f"{destination}: handler of {operation.method} {operation.path} is unresolved",
                )
                continue
            if len(handlers) > 1:
                self._gap(
                    CoverageReason.AMBIGUOUS_SERVICE,
                    operation.file,
                    operation.line,
                    f"{destination}: {operation.method} {operation.path} matches {len(handlers)} handlers; all are counted",
                )
            self._enter(destination, method, handlers, amount, stack)
        for remote in self.remote[service, method.key]:
            amount = times(
                multiplicity,
                PER_ITERATION if (remote.file, remote.line, remote.column) in self.loops else ONE,
            )
            if remote.destination is None:
                self._gap(
                    CoverageReason.DYNAMIC_DESTINATION,
                    remote.file,
                    remote.line,
                    f"{service}: {remote.label}: {remote.reason}",
                )
                continue
            self.demand[remote.destination].requests[remote.label].update(amount)
            target = (
                self.flow.method_at(remote.destination, *remote.handler) if remote.handler else None
            )
            if target is None:
                self._gap(
                    CoverageReason.UNSUPPORTED_SOURCE,
                    remote.file,
                    remote.line,
                    remote.reason
                    or f"{remote.destination}: handler of {remote.label} is unresolved",
                )
                continue
            self._enter(remote.destination, method, [target], amount, stack)


def operation_profiles(facts: FlowFacts) -> dict[tuple[str, str, str], OperationProfile]:
    """One profile per (service, HTTP method, declared path) of every provider endpoint."""
    return _profiles(facts)[1]


def _profiles(facts: FlowFacts) -> tuple[_Walk, dict[tuple[str, str, str], OperationProfile]]:
    walk = _Walk(OperationFlow(facts), facts)
    profiles: dict[tuple[str, str, str], OperationProfile] = {}
    for endpoint in facts.provider_endpoints:
        for path in endpoint.paths:
            for verb in endpoint.methods or ("ANY",):
                if (endpoint.service, verb, path) not in profiles:
                    profile = walk.profile(endpoint.service, endpoint, verb, path)
                    profiles[profile.entry] = profile
    return walk, profiles


def inventory(facts: FlowFacts) -> dict[str, dict]:
    """Per service: profiled endpoints, data-access and HTTP call sites, and what profiles reach.

    Audits compare this with an independent scan of the source to find what extraction misses.
    """
    walk, profiles = _profiles(facts)
    services: dict[str, dict] = {
        s.name: {"root": str(s.root), "endpoints": [], "data_access": [], "http_calls": []}
        for s in facts.services
    }

    def entry(service: str) -> dict:
        return services.setdefault(
            service, {"root": "", "endpoints": [], "data_access": [], "http_calls": []}
        )

    for profile in profiles.values():
        statements = sum(sum(d.work.values()) for d in profile.demand.values())
        accesses = sum(sum(d.data_accesses.values()) for d in profile.demand.values())
        entry(profile.service)["endpoints"].append(
            {
                "method": profile.method,
                "path": profile.path,
                "file": profile.file,
                "line": profile.line,
                "empty": not (statements or accesses),
                "gaps": len(profile.coverage),
            }
        )
    # Methods some source method calls (through dispatch): an unreached access in one of them
    # points at a missing edge; in a method nothing calls, at dead code or a framework callback.
    called = {
        (s.name, target.key)
        for s in facts.services
        for caller in walk.flow.methods(s.name)
        for callee in caller.calls
        for target in walk.flow.dispatch(s.name, callee)
    }
    # Message receivers and gRPC providers are entry points too, not dead code.
    for remote in facts.remote:
        if remote.destination and remote.handler:
            if target := walk.flow.method_at(remote.destination, *remote.handler):
                called.add((remote.destination, target.key))
    for access in facts.java.data_access:
        method = walk.flow.enclosing(access.service, access.file, access.line)
        key = (access.service, method.key) if method else None
        entry(access.service)["data_access"].append(
            {
                "file": access.file,
                "line": access.line,
                "kind": access.kind,
                "reached": key in walk.reached,
                "called": key in walk.reached or key in called,
            }
        )
    for operation in facts.rest.operations:
        entry(operation.source)["http_calls"].append(
            {
                "file": operation.file,
                "line": operation.line,
                "method": operation.method,
                "call": operation.call_name or "",
                "destination": operation.destination or "",
            }
        )
    return services


def unprofiled_services(facts: FlowFacts) -> tuple[CoverageIssue, ...]:
    """Services without a source provider endpoint: their requests have no profile to compare."""
    entries = {endpoint.service for endpoint in facts.provider_endpoints}
    return tuple(
        CoverageIssue(
            CoverageReason.UNSUPPORTED_SOURCE,
            service.root,
            0,
            f"{service.name}: no source provider endpoint; requests it handles are not profiled",
        )
        for service in facts.services
        if service.name not in entries
    )
