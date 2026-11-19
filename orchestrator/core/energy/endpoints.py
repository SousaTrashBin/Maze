"""Entry endpoints the energy profile walks, beyond the API endpoints contract checks use.

Two kinds of requests do work without a source API endpoint:

- Spring MVC view handlers (``@Controller`` methods returning a page, not a body).
- Handlers of a server interface that an OpenAPI generator writes at build time. Quarkus'
  ``quarkus-openapi-generator-server`` names each interface method after the spec's
  ``operationId``; the source class implementing that interface is the handler. MAZE reads the
  declared spec and binds by name; it never runs the generator.

They are energy-only: contract and drift checks would otherwise compare a spec with itself.
"""

from __future__ import annotations

from collections.abc import Mapping

from orchestrator.core.application import ContractDocument
from orchestrator.core.discovery.services import Service
from orchestrator.core.java.models import JavaEndpoint, JavaFacts

GENERATOR_SPEC = "quarkus.openapi.generator.server.spec"
GENERATOR_PACKAGE = "quarkus.openapi.generator.server.base-package"
_VERBS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}


def generated_endpoints(
    services: tuple[Service, ...],
    java: JavaFacts,
    contracts: tuple[ContractDocument, ...],
    configuration: Mapping[str, Mapping[str, str]],
) -> tuple[JavaEndpoint, ...]:
    """Spec operations bound to the one source method named after each operationId."""
    specs = {c.service: c for c in contracts}
    endpoints = []
    for service in services:
        config = configuration.get(service.root) or {}
        package = config.get(GENERATOR_PACKAGE)
        if not package or not config.get(GENERATOR_SPEC) or service.name not in specs:
            continue
        sites: dict[str, list[tuple[str, int]]] = {}
        for implementation in java.external_implementations:
            # The generator writes interfaces into the base package or a sub-package of it
            # (Super Heroes: <base>.resources).
            if implementation.service == service.name and any(
                i.startswith(package + ".") for i in implementation.interfaces
            ):
                for name, line in implementation.methods:
                    sites.setdefault(name, []).append((implementation.file, line))
        for path, item in specs[service.name].decode().get("paths", {}).items():
            if not isinstance(item, dict):
                continue
            for verb, operation in item.items():
                if verb not in _VERBS or not isinstance(operation, dict):
                    continue
                matches = sites.get(str(operation.get("operationId", "")), [])
                # No or several same-named methods: leave it unbound rather than guess.
                if len(matches) == 1:
                    file, line = matches[0]
                    endpoints.append(
                        JavaEndpoint(
                            service.name, file, line, (path,), False, False, (verb.upper(),)
                        )
                    )
    return tuple(endpoints)


def energy_endpoints(
    services: tuple[Service, ...],
    java: JavaFacts,
    provider: tuple[JavaEndpoint, ...],
    contracts: tuple[ContractDocument, ...],
    configuration: Mapping[str, Mapping[str, str]],
) -> tuple[JavaEndpoint, ...]:
    # Generated contracts (AutoOAS) may already list a view route; one route, one handler.
    served = {(e.service, path) for e in provider for path in e.paths}
    extra = (*java.view_endpoints, *generated_endpoints(services, java, contracts, configuration))
    return (*provider, *(e for e in extra if all((e.service, p) not in served for p in e.paths)))
