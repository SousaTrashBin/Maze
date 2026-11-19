"""JavaParser DTO facts, scoped per service and immutable across analysis jobs."""

from __future__ import annotations

import json
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.coverage import CoverageIssue
from orchestrator.core.discovery.services import Service
from orchestrator.core.java.inputs import (
    JavaAnalysisInputs,
    source_inputs,
    verify_inputs,
)
from orchestrator.core.java.models import (
    HttpReceiverKind,
    JavaClient,
    JavaClientMethod,
    JavaController,
    JavaDataAccess,
    JavaDto,
    JavaEndpoint,
    JavaEnergyMessage,
    JavaEnergyRpc,
    JavaExternalImplementation,
    JavaFacts,
    JavaGrpcBinding,
    JavaGrpcCall,
    JavaHttpCall,
    JavaLoopCall,
    JavaMessage,
    JavaPayload,
    JavaRequest,
    JavaResponse,
    JavaSourceMethod,
    JavaSourceSize,
)
from orchestrator.core.java.protocol import decode_java
from orchestrator.core.java.serialization import SerializerKind, serializer_context
from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.execution import execution_scope
from orchestrator.core.tooling.toolchain import TIMEOUT_SECONDS, run_tool_batch, tool_command

if TYPE_CHECKING:
    from orchestrator.core.communication.http import RestExtraction


def verify_serializers(
    root: Path,
    dtos: tuple[JavaDto, ...],
    services: tuple[Service, ...],
    *,
    cache: ExtractionCache | None = None,
    endpoints: tuple[JavaEndpoint, ...] = (),
) -> None:
    """Bind saved model selection to the dependency evidence rather than trusting a label."""
    contexts = {s.name: serializer_context(root, s, services, cache=cache) for s in services}
    for dto in dtos:
        kind, evidence = contexts[dto.service]
        if dto.serializer_evidence != evidence or dto.serializer is not kind:
            raise ValueError("Prepared serializer selection disagrees with its source evidence")
    for endpoint in endpoints:
        if endpoint.response_type is not None or endpoint.response_media is not None:
            if contexts[endpoint.service][0] is not SerializerKind.JACKSON:
                raise ValueError(
                    "Prepared provider serializer selection disagrees with source evidence"
                )


async def extract_java(
    target: Path,
    services: tuple[Service, ...],
    inputs: tuple[JavaAnalysisInputs, ...] | None = None,
    *,
    cache: ExtractionCache | None = None,
) -> JavaFacts:
    target = target.resolve()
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
                cache.java = None
                cache.java_services = services
                cache.java_inputs = inputs
                cache.java_fingerprint = ()
                verify_inputs(target, inputs, services, file_hashes=cache.captured_hashes)
                cache.java = await _extract_java(target, services, inputs, cache=cache)
                cache.java_fingerprint = identity
            elif cache.captured_hashes is None:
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
    # Resolution-only libraries cannot produce facts without owned compilation units.
    selected = tuple(
        (service, item) for service, item in zip(services, inputs, strict=True) if item.sources
    )
    if not selected:
        return JavaFacts()
    services = tuple(service for service, _ in selected)
    inputs = tuple(item for _, item in selected)
    dtos: list[JavaDto] = []
    responses: list[JavaResponse] = []
    requests: list[JavaRequest] = []
    http_calls: list[JavaHttpCall] = []
    client_methods: list[JavaClientMethod] = []
    clients: list[JavaClient] = []
    customizations: list[CoverageIssue] = []
    source_methods: list[JavaSourceMethod] = []
    grpc_calls: list[JavaGrpcCall] = []
    grpc_bindings: list[JavaGrpcBinding] = []
    data_access: list[JavaDataAccess] = []
    views: list[JavaEndpoint] = []
    implementations: list[JavaExternalImplementation] = []
    iterations: list[JavaLoopCall] = []
    energy_messages: list[JavaEnergyMessage] = []
    energy_rpc: list[JavaEnergyRpc] = []
    source_sizes: list[JavaSourceSize] = []
    coverage: list[CoverageIssue] = []
    controllers: list[JavaController] = []
    endpoints: list[JavaEndpoint] = []
    loops: list[JavaLoopCall] = []
    messages: list[JavaMessage] = []
    payloads: list[JavaPayload] = []

    serializers = [
        serializer_context(target, service, services, cache=cache) for service in services
    ]
    jobs = []
    with (
        tempfile.TemporaryDirectory(prefix="maze-java-inputs-") as temporary,
        execution_scope(cache.execution if cache is not None else None),
    ):
        for index, (service, analysis_inputs) in enumerate(zip(services, inputs, strict=True)):
            directory = (target / service.root).resolve()
            boundary = Path(temporary) / f"inputs-{index}.json"
            boundary.write_text(
                json.dumps(
                    {
                        "source_roots": [str(target / p) for p in analysis_inputs.source_roots],
                        "sources": [str(target / p.path) for p in analysis_inputs.sources],
                        "resolution_root": str(target),
                        "resolution_sources": [
                            str(target / p.path) for p in analysis_inputs.resolution_sources
                        ],
                    }
                )
            )
            jobs.append((str(directory), str(boundary)))
        extracted = await run_tool_batch("javaparser", tuple(jobs))
    for service, analysis_inputs, (directory_path, _), serialization, payload in zip(
        services, inputs, jobs, serializers, extracted, strict=True
    ):
        serializer, serializer_evidence = serialization
        data: Any = json.loads(payload)
        facts = decode_java(
            data, target, Path(directory_path), service, services, serializer, serializer_evidence
        )
        if {s.file for s in facts.source_sizes} != {s.path for s in analysis_inputs.sources}:
            raise ScanError("JavaParser source-size inventory disagrees with owned inputs")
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
        source_methods.extend(facts.source_methods)
        grpc_calls.extend(facts.grpc_calls)
        grpc_bindings.extend(facts.grpc_bindings)
        data_access.extend(facts.data_access)
        source_sizes.extend(facts.source_sizes)
        views.extend(facts.view_endpoints)
        implementations.extend(facts.external_implementations)
        iterations.extend(facts.iterations)
        energy_messages.extend(facts.energy_messages)
        energy_rpc.extend(facts.energy_rpc)
    if cache is None or cache.target != target or cache.captured_hashes is None:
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
        tuple(source_methods),
        tuple(grpc_calls),
        tuple(source_sizes),
        tuple(grpc_bindings),
        tuple(data_access),
        tuple(views),
        tuple(implementations),
        tuple(iterations),
        tuple(energy_messages),
        tuple(energy_rpc),
    )


def source_witness_facts(
    root: Path, services: tuple[Service, ...], files: frozenset[str], cache: ExtractionCache
) -> JavaFacts:
    """Revalidate witness-owning services with their full source-resolution context."""
    cache.verify_java_context()
    if cache.java is not None:
        return cache.java
    if cache.witness_java is not None and files.issubset(cache.witness_java_files):
        return cache.witness_java
    files = files | cache.witness_java_files
    inputs = cache.java_inputs if cache.java_inputs is not None else source_inputs(root, services)
    captured_hashes = cache.captured_hashes if cache.target == root else None
    verify_inputs(root, inputs, services, file_hashes=captured_hashes)
    methods: list[JavaSourceMethod] = []
    calls: list[JavaHttpCall] = []
    endpoints: list[JavaEndpoint] = []
    parsed_files: set[str] = set()
    for service, selected in zip(services, inputs, strict=True):
        if not any(i.path in files for i in selected.sources):
            continue
        source_files = [root / i.path for i in selected.sources]
        parsed_files.update(i.path for i in selected.sources)
        with tempfile.TemporaryDirectory(prefix="maze-witness-inputs-") as temporary:
            boundary = Path(temporary) / "inputs.json"
            boundary.write_text(
                json.dumps(
                    {
                        "source_roots": [str(root / p) for p in selected.source_roots],
                        "sources": [str(p) for p in source_files],
                        "resolution_root": str(root),
                        "resolution_sources": [
                            str(root / p.path) for p in selected.resolution_sources
                        ],
                    }
                )
            )
            try:
                result = subprocess.run(
                    (*tool_command("javaparser"), str(root / service.root), str(boundary)),
                    capture_output=True,
                    timeout=TIMEOUT_SECONDS,
                    check=True,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise ScanError(
                    "Static source witness verification failed; analysis is incomplete"
                ) from exc
            facts = decode_java(
                json.loads(result.stdout),
                root,
                root / service.root,
                service,
                services,
                SerializerKind.UNKNOWN,
                (),
            )
        methods.extend(facts.source_methods)
        calls.extend(facts.http_calls)
        endpoints.extend(facts.endpoints)
    if captured_hashes is None:
        verify_inputs(root, inputs, services)
    cache.witness_java = JavaFacts(
        http_calls=tuple(calls), source_methods=tuple(methods), endpoints=tuple(endpoints)
    )
    cache.witness_java_files = frozenset(parsed_files)
    return cache.witness_java


def verify_http_receivers(
    root: Path, services: tuple[Service, ...], rest: RestExtraction, cache: ExtractionCache
) -> None:
    files = frozenset(w.file for w in rest.destination_witnesses)
    if not files:
        return
    facts = source_witness_facts(root, services, files, cache)
    counts = Counter((c.file, c.line) for c in facts.http_calls)
    supported = {
        (c.file, c.line, c.column, c.name)
        for c in facts.http_calls
        if c.receiver
        in {HttpReceiverKind.SUPPORTED, HttpReceiverKind.WEBCLIENT, HttpReceiverKind.RESTCLIENT}
        and counts[c.file, c.line] == 1
    }
    if any((w.file, w.line, w.column, w.name) not in supported for w in rest.destination_witnesses):
        raise ValueError(
            "Prepared destination witness disagrees with source HTTP receiver qualification"
        )
