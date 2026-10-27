"""Typed domain decoding at the portable preparation JSON boundary."""

import json
from pathlib import Path
from types import MappingProxyType
from typing import Any

from orchestrator.core.capabilities import CapabilityStatus, ExtractionCapability
from orchestrator.core.communication.http import (
    HttpClientBinding,
    HttpDestinationWitness,
    RestExtraction,
    RestOperation,
)
from orchestrator.core.communication.resilience import ClientResilience
from orchestrator.core.contracts.buf import BufFacts, ProtoImage, proto_source_path
from orchestrator.core.contracts.generation import (
    GeneratedContract,
    GenerationEngine,
    GenerationInput,
    GenerationSelection,
)
from orchestrator.core.contracts.protobuf import ProtoBundle
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.maven import MavenDependency, MavenPlugin, MavenProject
from orchestrator.core.discovery.services import Service, owner
from orchestrator.core.integrations.autooas import AutoOasOperation
from orchestrator.core.java.inputs import (
    JavaAnalysisInputs,
    JavaDependencyArtifact,
    JavaInputIdentity,
    JavaResolutionContext,
    JavaResolutionState,
)
from orchestrator.core.java.models import (
    HttpReceiverKind,
    JavaController,
    JavaDto,
    JavaEndpoint,
    JavaField,
    JavaLoopCall,
    JavaPayload,
    JavaResponseKind,
)
from orchestrator.core.java.serialization import SerializerKind
from orchestrator.core.presentation import SourceExcerpt
from orchestrator.core.source import contained


def decode_maven(data: dict[str, Any], target: Path) -> tuple[tuple[Path, MavenProject], ...]:
    modules = tuple(
        (
            contained(target, p["path"]),
            MavenProject(
                group_id=p["group"],
                artifact_id=p["artifact"],
                packaging=p["packaging"],
                properties=MappingProxyType({}),
                dependencies=tuple(
                    MavenDependency(d["group"], d["artifact"], d["scope"], d["version"])
                    for d in p["dependencies"]
                ),
                plugins=tuple(MavenPlugin(name) for name in p["plugins"]),
            ),
        )
        for p in data["maven"]
    )
    return modules


def decode_http(
    data: dict[str, Any], target: Path
) -> tuple[RestExtraction, tuple[ClientResilience, ...]]:
    for operation in data["rest_operations"]:
        media = operation["response_media"]
        if media is not None and (
            not isinstance(media, list) or not all(isinstance(m, str) and m for m in media)
        ):
            raise ValueError("Invalid prepared REST response media")
    operations = tuple(
        RestOperation(
            **{
                **op,
                "routing_sources": tuple(SourceExcerpt(**s) for s in op.get("routing_sources", ())),
                "query_parameters": tuple(op["query_parameters"]),
                "header_parameters": tuple(op["header_parameters"]),
                "response_kind": JavaResponseKind(op["response_kind"]),
                "receiver": HttpReceiverKind(op["receiver"]),
                "contract_coverage_reason": CoverageReason(op["contract_coverage_reason"])
                if op["contract_coverage_reason"] is not None
                else None,
                "request_media": tuple(op["request_media"])
                if op["request_media"] is not None
                else None,
                "response_media": tuple(op["response_media"])
                if op["response_media"] is not None
                else None,
            }
        )
        for op in data["rest_operations"]
    )
    rest = RestExtraction(
        operations,
        tuple(
            CoverageIssue(
                CoverageReason(c["reason"]),
                c["file"],
                c["line"],
                c["detail"],
                c.get("column", 0),
                c.get("call_name"),
            )
            for c in data["rest_coverage"]
        ),
    )
    for dto in data["java_dtos"]:
        if "ignores_unknown" not in dto or (
            dto["ignores_unknown"] is not None and type(dto["ignores_unknown"]) is not bool
        ):
            raise ValueError("Invalid prepared unknown-property policy")
    dtos = tuple(
        JavaDto(
            **{
                **dto,
                "fields": tuple(JavaField.parse(f) for f in dto["fields"]),
                "limits": tuple(dto["limits"]),
                "serializer": SerializerKind(dto["serializer"]),
                "serializer_evidence": tuple(dto["serializer_evidence"]),
            }
        )
        for dto in data["java_dtos"]
    )
    from orchestrator.core.discovery.deployment import DestinationKind

    clients = tuple(
        HttpClientBinding(
            **{
                **row,
                "destination_kind": DestinationKind(row["destination_kind"]),
                "receiver": HttpReceiverKind(row["receiver"]),
            }
        )
        for row in data["http_clients"]
    )
    from orchestrator.core.communication.resilience import ClientResilience, ProtectionEvidence

    resilience = tuple(
        ClientResilience(
            **{
                **row,
                "evidence": tuple(ProtectionEvidence(**e) for e in row["evidence"]),
                "coverage": tuple(row["coverage"]),
            }
        )
        for row in data["client_resilience"]
    )
    controllers = tuple(
        JavaController(**{**row, "fields": tuple(row["fields"])})
        for row in data["java_controllers"]
    )
    endpoints = tuple(JavaEndpoint.parse(row) for row in data["java_endpoints"])
    for endpoint in endpoints:
        contained(target, endpoint.file)
        if (
            Path(endpoint.file).is_absolute()
            or owner(endpoint.file, tuple(Service(s["name"], s["root"]) for s in data["services"]))
            != endpoint.service
        ):
            raise ValueError("Prepared Java/HTTP provenance is inconsistent for endpoint")
    loops = tuple(JavaLoopCall(**row) for row in data["java_loops"])
    capabilities = tuple(
        ExtractionCapability(
            row["service"],
            row["check_id"],
            row["adapter"],
            CapabilityStatus(row["status"]),
            row["detail"],
        )
        for row in data["extraction_capabilities"]
    )
    payloads = tuple(JavaPayload(**row) for row in data["java_payloads"])
    rest = RestExtraction(
        rest.operations,
        rest.coverage,
        dtos,
        clients,
        controllers,
        endpoints,
        loops,
        payloads,
        capabilities,
        tuple(HttpDestinationWitness(**row) for row in data["http_destination_witnesses"]),
    )
    for dto in dtos:
        contained(target, dto.file)
        if (
            Path(dto.file).is_absolute()
            or owner(dto.file, tuple(Service(s["name"], s["root"]) for s in data["services"]))
            != dto.service
            or dto.line < 1
        ):
            raise ValueError("Prepared DTO provenance is inconsistent")

    return rest, resilience


def decode_buf(data: dict[str, Any]) -> BufFacts:
    def images(rows: list[dict[str, Any]]) -> tuple[ProtoImage, ...]:
        result = []
        for row in rows:
            image = ProtoImage(
                row["service"],
                row["document"],
                tuple(row["rpc_services"]),
                tuple(row["files"]),
                tuple(row["source_names"]),
            )
            descriptor = json.loads(image.document)
            if (
                not isinstance(descriptor, dict)
                or not isinstance(descriptor.get("file"), list)
                or not image.files
                or len(image.source_names) != len(image.files)
                or len(set(image.source_names)) != len(image.source_names)
            ):
                raise ValueError("Invalid prepared Buf descriptors")
            actual_services = tuple(
                sorted(
                    ".".join(filter(None, (file.get("package", ""), rpc["name"])))
                    for file in descriptor["file"]
                    for rpc in file.get("service", [])
                )
            )
            if image.rpc_services != actual_services:
                raise ValueError("Prepared Buf RPC identities disagree with descriptors")
            if not set(image.source_names).issubset(file["name"] for file in descriptor["file"]):
                raise ValueError("Prepared Buf source names disagree with descriptors")
            for descriptor_file in descriptor["file"]:
                name = descriptor_file.get("name")
                if (
                    not isinstance(name, str)
                    or Path(name).is_absolute()
                    or ".." in Path(name).parts
                ):
                    raise ValueError("Invalid prepared Buf descriptor name")
            for file in (*image.files, *image.source_names):
                if Path(file).is_absolute() or ".." in Path(file).parts:
                    raise ValueError("Invalid prepared protobuf image provenance")
            result.append(image)
        return tuple(result)

    facts = BufFacts(
        images(data["buf"]["images"]),
        images(data["buf"]["baseline_images"]),
        tuple(
            CoverageIssue(
                CoverageReason(c["reason"]),
                c["file"],
                c["line"],
                c["detail"],
                c.get("column", 0),
                c.get("call_name"),
            )
            for c in data["buf"]["coverage"]
        ),
    )
    return facts


def decode_generated(rows: list[dict[str, Any]]) -> tuple[GeneratedContract, ...]:
    return tuple(
        GeneratedContract(
            **{
                **row,
                "document": json.dumps(row["document"], sort_keys=True, separators=(",", ":")),
                "inputs": tuple(GenerationInput(**i) for i in row["inputs"]),
                "manifest": GenerationInput(**row["manifest"]),
                "engine": GenerationEngine(row["engine"]),
                "coverage": tuple(row["coverage"]),
                "selection": GenerationSelection(row["selection"]),
                "operations": tuple(AutoOasOperation.parse(o) for o in row["operations"]),
            }
        )
        for row in rows
    )


def decode_java(
    data: dict[str, Any],
) -> tuple[tuple[GeneratedContract, ...], tuple[JavaAnalysisInputs, ...]]:
    generated = decode_generated(data["generated_contracts"])
    inputs = tuple(
        JavaAnalysisInputs(
            **{
                **row,
                "source_roots": tuple(row["source_roots"]),
                "sources": tuple(JavaInputIdentity(**i) for i in row["sources"]),
                "dependencies": tuple(JavaDependencyArtifact(**i) for i in row["dependencies"]),
                "resolution": JavaResolutionContext(
                    **{
                        **row["resolution"],
                        "state": JavaResolutionState(row["resolution"]["state"]),
                        "profiles": tuple(row["resolution"]["profiles"]),
                        "build_inputs": tuple(
                            JavaInputIdentity(**i) for i in row["resolution"]["build_inputs"]
                        ),
                    }
                ),
                "manifest": JavaInputIdentity(**row["manifest"]) if row["manifest"] else None,
            }
        )
        for row in data["java_inputs"]
    )
    return generated, inputs


def verify_http(target: Path, services: tuple[Service, ...], rest: RestExtraction) -> None:
    names = {service.name for service in services}
    for operation in rest.operations:
        if any(
            source.file != operation.file or source.line < operation.line
            for source in operation.routing_sources
        ):
            raise ValueError("Prepared REST routing source provenance is inconsistent")
        if (
            type(operation.column) is not int
            or operation.column < 0
            or operation.request_present is not None
            and type(operation.request_present) is not bool
            or operation.request_type is not None
            and not isinstance(operation.request_type, str)
            or operation.request_media is not None
            and not all(isinstance(m, str) for m in operation.request_media)
            or operation.response_media is not None
            and (
                not isinstance(operation.response_media, tuple)
                or not all(isinstance(m, str) and m for m in operation.response_media)
            )
            or type(operation.request_body_known) is not bool
            or operation.request_body_known != (operation.request_present is not None)
        ):
            raise ValueError("Invalid prepared REST request fact")
    structural: tuple[
        HttpClientBinding | JavaController | JavaEndpoint | JavaLoopCall | JavaPayload, ...
    ] = (
        *rest.clients,
        *rest.controllers,
        *rest.endpoints,
        *rest.loops,
        *rest.payloads,
    )
    for fact in structural:
        if isinstance(fact, JavaLoopCall) and (
            type(fact.column) is not int or fact.column < 1 or not isinstance(fact.name, str)
        ):
            raise ValueError("Invalid prepared loop call identity")
        if isinstance(fact, JavaPayload) and (
            not isinstance(fact.parameter, str)
            or not isinstance(fact.type, str)
            or type(fact.validated) is not bool
            or fact.json is not None
            and type(fact.json) is not bool
        ):
            raise ValueError("Invalid prepared payload fact")
        contained(target, fact.file)
        fact_service = fact.source if isinstance(fact, HttpClientBinding) else fact.service
        if (
            Path(fact.file).is_absolute()
            or type(fact.line) is not int
            or fact.line < 1
            or owner(fact.file, services) != fact_service
        ):
            raise ValueError("Prepared Java/HTTP provenance is inconsistent")
        if (
            isinstance(fact, HttpClientBinding)
            and fact.destination is not None
            and fact.destination not in names
        ):
            raise ValueError("Prepared HTTP client destination is unknown")
        if isinstance(fact, HttpClientBinding) and fact.check_id not in {
            "annotated-http-client",
            "rest-exchange",
        }:
            raise ValueError("Invalid prepared HTTP provenance kind")
        if isinstance(fact, JavaEndpoint) and (
            type(fact.versioned) is not bool
            or type(fact.uncertain) is not bool
            or any(not isinstance(route, str) for route in fact.paths)
        ):
            raise ValueError("Invalid prepared Java endpoint")
    for operation in rest.operations:
        if (
            Path(operation.file).is_absolute()
            or owner(operation.file, services) != operation.source
        ):
            raise ValueError("Prepared REST ownership is inconsistent")
        if operation.destination is not None and operation.destination not in names:
            raise ValueError("Prepared REST destination is unknown")


def verify_protobuf(
    target: Path,
    baseline: Path | None,
    services: tuple[Service, ...],
    buf: BufFacts,
    bundle: ProtoBundle,
) -> None:
    names = {service.name for service in services}
    for image in buf.images:
        if image.service not in names:
            raise ValueError("Prepared Buf service is unknown")
        service_root = next(service.root for service in services if service.name == image.service)
        for file, source_name in zip(image.files, image.source_names, strict=True):
            contained(target, file)
            if proto_source_path(Path(file).relative_to(service_root)).as_posix() != source_name:
                raise ValueError("Prepared Buf source mapping is inconsistent")
            if owner(file, services) != image.service:
                raise ValueError("Prepared Buf ownership is inconsistent")
    if buf.baseline_images and baseline is None:
        raise ValueError("Prepared baseline protobuf descriptors lack a baseline")
    if baseline is not None:
        from orchestrator.core.discovery.services import discover_services

        baseline_services = discover_services(baseline)
        for image in buf.baseline_images:
            for file in image.files:
                contained(baseline, file)
                if owner(file, baseline_services) != image.service:
                    raise ValueError("Prepared baseline Buf ownership is inconsistent")
    for contract in bundle.contracts:
        if Path(contract.file).is_absolute() or owner(contract.file, services) != contract.owner:
            raise ValueError("Prepared protobuf ownership is inconsistent")
