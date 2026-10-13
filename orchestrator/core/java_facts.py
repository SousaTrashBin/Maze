"""JavaParser DTO facts, scoped per service and immutable across analysis jobs."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from orchestrator.core.cache import ExtractionCache, current_cache
from orchestrator.core.coverage import CoverageIssue
from orchestrator.core.java_inputs import (
    JavaAnalysisInputs,
    dependency_coverage,
    source_inputs,
    validate_dependencies,
    verify_inputs,
)
from orchestrator.core.java_protocol import decode_java
from orchestrator.core.java_types import HttpReceiverKind as HttpReceiverKind
from orchestrator.core.java_types import JavaAnnotation as JavaAnnotation
from orchestrator.core.java_types import JavaClient as JavaClient
from orchestrator.core.java_types import JavaClientMethod as JavaClientMethod
from orchestrator.core.java_types import JavaController as JavaController
from orchestrator.core.java_types import JavaDto as JavaDto
from orchestrator.core.java_types import JavaEndpoint as JavaEndpoint
from orchestrator.core.java_types import JavaFacts as JavaFacts
from orchestrator.core.java_types import JavaField as JavaField
from orchestrator.core.java_types import JavaHttpCall as JavaHttpCall
from orchestrator.core.java_types import JavaLoopCall as JavaLoopCall
from orchestrator.core.java_types import JavaMessage as JavaMessage
from orchestrator.core.java_types import JavaPayload as JavaPayload
from orchestrator.core.java_types import JavaRequest as JavaRequest
from orchestrator.core.java_types import JavaResponse as JavaResponse
from orchestrator.core.java_types import JavaResponseKind as JavaResponseKind
from orchestrator.core.java_types import JavaType as JavaType
from orchestrator.core.java_types import shape_agrees as shape_agrees
from orchestrator.core.java_types import wire_type as wire_type
from orchestrator.core.serialization import serializer_context
from orchestrator.core.services import Service
from orchestrator.core.toolchain import run_tool


def verify_serializers(
    root: Path,
    dtos: tuple[JavaDto, ...],
    services: tuple[Service, ...],
    *,
    cache: ExtractionCache | None = None,
) -> None:
    """Bind saved model selection to the dependency evidence rather than trusting a label."""
    contexts = {s.name: serializer_context(root, s, services, cache=cache) for s in services}
    for dto in dtos:
        kind, evidence = contexts[dto.service]
        if dto.serializer_evidence != evidence or dto.serializer is not kind:
            raise ValueError("Prepared serializer selection disagrees with its source evidence")


async def extract_java(
    target: Path,
    services: tuple[Service, ...],
    inputs: tuple[JavaAnalysisInputs, ...] | None = None,
    *,
    cache: ExtractionCache | None = None,
) -> JavaFacts:
    target = target.resolve()
    cache = current_cache(cache)
    if inputs is None and cache is not None and cache.target == target:
        inputs = cache.java_inputs
    inputs = inputs if inputs is not None else source_inputs(target, services)
    identity = tuple(i.fingerprint for i in inputs)
    if cache is not None and cache.target == target:
        async with cache.java_lock:
            if (
                cache.java is None
                or cache.java_services != services
                or cache.java_fingerprint != identity
            ):
                cache.rest = None
                cache.graph = None
                cache.java = None
                cache.java_services = services
                cache.java_inputs = inputs
                cache.java_fingerprint = ()
                verify_inputs(target, inputs, services)
                cache.java = await _extract_java(target, services, inputs, cache=cache)
                cache.java_fingerprint = identity
            else:
                verify_inputs(target, inputs, services)
            return cache.java
    verify_inputs(target, inputs, services)
    return await _extract_java(target, services, inputs, cache=cache)


async def _extract_java(
    target: Path,
    services: tuple[Service, ...],
    inputs: tuple[JavaAnalysisInputs, ...],
    *,
    cache: ExtractionCache | None = None,
) -> JavaFacts:
    dtos: list[JavaDto] = []
    responses: list[JavaResponse] = []
    requests: list[JavaRequest] = []
    http_calls: list[JavaHttpCall] = []
    client_methods: list[JavaClientMethod] = []
    clients: list[JavaClient] = []
    customizations: list[CoverageIssue] = []
    coverage: list[CoverageIssue] = []
    controllers: list[JavaController] = []
    endpoints: list[JavaEndpoint] = []
    loops: list[JavaLoopCall] = []
    messages: list[JavaMessage] = []
    payloads: list[JavaPayload] = []
    for service, analysis_inputs in zip(services, inputs, strict=True):
        directory = (target / service.root).resolve()
        serializer, serializer_evidence = serializer_context(target, service, services, cache=cache)
        validate_dependencies(target, analysis_inputs)
        coverage.extend(dependency_coverage(analysis_inputs))
        # Target JARs are solver inputs, never entries on the analyzer's runtime classpath.
        with tempfile.TemporaryDirectory(prefix="maze-java-inputs-") as temporary:
            boundary = Path(temporary) / "inputs.json"
            boundary.write_text(
                json.dumps(
                    {
                        "source_roots": [str(target / p) for p in analysis_inputs.source_roots],
                        "sources": [str(target / p.path) for p in analysis_inputs.sources],
                        "dependencies": [
                            str(target / p.path) for p in analysis_inputs.dependencies
                        ],
                    }
                )
            )
            data: Any = json.loads(await run_tool("javaparser", str(directory), str(boundary)))
        facts = decode_java(
            data, target, directory, service, services, serializer, serializer_evidence
        )
        dtos.extend(facts.dtos)
        responses.extend(facts.responses)
        coverage.extend(facts.coverage)
        controllers.extend(facts.controllers)
        endpoints.extend(facts.endpoints)
        loops.extend(facts.loops)
        messages.extend(facts.messages)
        payloads.extend(facts.payloads)
        requests.extend(facts.requests)
        http_calls.extend(facts.http_calls)
        client_methods.extend(facts.client_methods)
        clients.extend(facts.clients)
        customizations.extend(facts.customizations)
    verify_inputs(target, inputs, services)
    return JavaFacts(
        tuple(dtos),
        tuple(responses),
        tuple(coverage),
        tuple(controllers),
        tuple(endpoints),
        tuple(loops),
        tuple(messages),
        tuple(payloads),
        tuple(requests),
        tuple(http_calls),
        tuple(client_methods),
        tuple(clients),
        tuple(customizations),
    )
