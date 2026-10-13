"""Typed domain decoding at the portable preparation JSON boundary."""

import json
from pathlib import Path
from types import MappingProxyType
from typing import Any

from orchestrator.core.buf_contracts import BufFacts, ProtoImage
from orchestrator.core.capabilities import (
    CapabilityStatus,
    ExtractionCapability,
)
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.java_facts import (
    JavaController,
    JavaDto,
    JavaEndpoint,
    JavaField,
    JavaLoopCall,
    JavaPayload,
    JavaResponseKind,
)
from orchestrator.core.java_inputs import (
    JavaAnalysisInputs,
    JavaDependencyArtifact,
    JavaInputIdentity,
    JavaResolutionContext,
    JavaResolutionState,
)
from orchestrator.core.maven import MavenDependency, MavenPlugin, MavenProject
from orchestrator.core.openapi_generation import (
    GeneratedContract,
    GenerationEngine,
    GenerationInput,
)
from orchestrator.core.presentation import SourceExcerpt
from orchestrator.core.resilience import ClientResilience
from orchestrator.core.rest import HttpClientBinding, RestExtraction, RestOperation
from orchestrator.core.serialization import SerializerKind
from orchestrator.core.services import Service, owner
from orchestrator.pipeline.identity import contained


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
    operations = tuple(
        RestOperation(
            **{
                **op,
                "routing_sources": tuple(SourceExcerpt(**s) for s in op.get("routing_sources", ())),
                "query_parameters": tuple(op["query_parameters"]),
                "header_parameters": tuple(op["header_parameters"]),
                "response_kind": JavaResponseKind(op["response_kind"]),
                "contract_coverage_reason": CoverageReason(op["contract_coverage_reason"])
                if op["contract_coverage_reason"] is not None
                else None,
                "request_media": tuple(op["request_media"])
                if op["request_media"] is not None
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
    from orchestrator.core.deployment import DestinationKind

    clients = tuple(
        HttpClientBinding(**{**row, "destination_kind": DestinationKind(row["destination_kind"])})
        for row in data["http_clients"]
    )
    from orchestrator.core.resilience import ClientResilience, ProtectionEvidence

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
    endpoints = tuple(
        JavaEndpoint(**{**row, "paths": tuple(row["paths"])}) for row in data["java_endpoints"]
    )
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


def decode_java(
    data: dict[str, Any],
) -> tuple[tuple[GeneratedContract, ...], tuple[JavaAnalysisInputs, ...]]:
    generated = tuple(
        GeneratedContract(
            **{
                **row,
                "document": json.dumps(row["document"], sort_keys=True, separators=(",", ":")),
                "inputs": tuple(GenerationInput(**i) for i in row["inputs"]),
                "manifest": GenerationInput(**row["manifest"]),
                "engine": GenerationEngine(row["engine"]),
                "coverage": tuple(row["coverage"]),
            }
        )
        for row in data["generated_contracts"]
    )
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
