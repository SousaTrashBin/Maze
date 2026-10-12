"""Versioned portable artifact codec; source paths are rebound and verified on load."""

import hashlib
import json
import tempfile
from dataclasses import asdict, replace
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

import networkx as nx

from orchestrator.core.buf_contracts import BufFacts, ProtoImage, proto_source_path
from orchestrator.core.cache import ExtractionCache
from orchestrator.core.capabilities import (
    EXTRACTION_CHECK_IDS,
    CapabilityStatus,
    ExtractionCapability,
)
from orchestrator.core.code2dfd import architecture_from_dict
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
from orchestrator.core.models import Severity
from orchestrator.core.openapi_generation import (
    ContractSource,
    GeneratedContract,
    GenerationEngine,
    GenerationInput,
)
from orchestrator.core.presentation import SourceExcerpt
from orchestrator.core.protobuf import bundle_from_dict, bundle_to_dict
from orchestrator.core.rest import HttpClientBinding, RestExtraction, RestOperation
from orchestrator.core.scanner import SemgrepFinding, SemgrepScan
from orchestrator.core.serialization import SerializerKind
from orchestrator.core.services import Service, owner
from orchestrator.core.toolchain import tool_versions
from orchestrator.core.topology import (
    CommunicationKind,
    ExecutionCondition,
    ServiceCall,
    UnresolvedCall,
)

if TYPE_CHECKING:
    from orchestrator.pipeline.preparation import PreparedAnalysis

SCHEMA_VERSION = 22

# Each module has one owner; repository-wide context is never sliced by service.
MODULES = {
    "services": ("services", "affected", "changes"),
    "http": (
        "rest_operations",
        "http_clients",
        "client_resilience",
        "java_controllers",
        "java_endpoints",
        "java_loops",
        "java_payloads",
        "java_dtos",
        "rest_coverage",
        "extraction_capabilities",
    ),
    "topology": ("calls", "graph", "coverage"),
    "architecture": ("architecture",),
    "contracts": (
        "specs",
        "baseline_specs",
        "spec_paths",
        "baseline_spec_paths",
        "contract_coverage",
        "baseline_contract_coverage",
        "generated_contracts",
        "contract_source",
    ),
    "protobuf": ("protobuf", "buf"),
    "maven": ("maven",),
    "java": ("java_inputs",),
    "scans": ("scans",),
}


def to_dict(self: "PreparedAnalysis") -> dict[str, Any]:
    target = self.cache.target
    return {
        "schema_version": SCHEMA_VERSION,
        "deployment_context": self.cache.deployment_context.metadata()
        if self.cache.deployment_context is not None
        else None,
        "architecture": self.model.architecture.to_dict()
        if self.model.architecture is not None
        else None,
        "java_inputs": [asdict(i) for i in self.model.java_inputs],
        "toolchain": dict(tool_versions()),
        "sample": self.sample,
        "source_revision": self.source_revision,
        "source_fingerprint": self.source_fingerprint,
        "baseline_fingerprint": self.baseline_fingerprint,
        "rule_fingerprint": self.rule_fingerprint,
        "services": [{"name": s.name, "root": s.root} for s in self.services],
        "affected": list(self.affected),
        "changes": self.changes,
        "rest_operations": [asdict(op) for op in self.model.rest.operations],
        "http_clients": [asdict(client) for client in self.model.rest.clients],
        "client_resilience": [asdict(fact) for fact in self.model.resilience],
        "java_controllers": [asdict(controller) for controller in self.model.rest.controllers],
        "java_endpoints": [asdict(endpoint) for endpoint in self.model.rest.endpoints],
        "java_loops": [asdict(loop) for loop in self.model.rest.loops],
        "java_payloads": [asdict(payload) for payload in self.model.rest.payloads],
        "java_dtos": [asdict(dto) for dto in self.model.rest.dtos],
        "rest_coverage": [c.to_dict() for c in self.model.rest.coverage],
        "extraction_capabilities": [c.to_dict() for c in self.model.rest.capabilities],
        "protobuf": bundle_to_dict(self.model.protobuf),
        "buf": asdict(self.model.buf),
        "baseline_contract_coverage": [c.to_dict() for c in self.model.baseline_contract_coverage],
        "contract_coverage": [c.to_dict() for c in self.model.contract_coverage],
        "coverage": [c.to_dict() for c in self.model.coverage],
        "calls": [
            {
                "source": c.source,
                "destination": c.destination,
                "file": c.file.as_posix(),
                "line": c.line,
                "check_id": c.check_id,
                "communication": c.communication.value,
                "condition": c.condition.value,
            }
            for c in self.model.calls
        ],
        "graph": {
            "nodes": sorted(s.name for s in self.model.services),
            "edges": self.model.edges,
            "unresolved": [
                {"file": str(call.file), "line": call.line}
                for call in self.model.calls
                if call.destination is None
            ],
        },
        # No source lines, configuration values, or Maven properties are persisted.
        "scans": {
            rule: [
                {
                    "path": finding.path.relative_to(target).as_posix(),
                    "line": finding.line,
                    "message": finding.message,
                    "severity": finding.severity.value,
                    "check_id": finding.check_id,
                }
                for finding in scan.findings
            ]
            for rule, scan in self.cache.scans.items()
            if rule != "graph-rules.yml"
        },
        "maven": [
            {
                "path": project.path,
                "group": project.group_id,
                "artifact": project.artifact_id,
                "packaging": project.packaging,
                "dependencies": [
                    {
                        "group": d.group_id,
                        "artifact": d.artifact_id,
                        "scope": d.scope,
                        "version": d.version,
                    }
                    for d in project.dependencies
                ],
                "plugins": [p.artifact_id for p in project.plugins],
            }
            for project in self.model.modules
        ],
        "specs": {c.service: c.decode() for c in self.model.contracts},
        "spec_paths": {c.service: list(c.paths) for c in self.model.contracts},
        "baseline_spec_paths": {c.service: list(c.paths) for c in self.model.baseline_contracts},
        "baseline_specs": {c.service: c.decode() for c in self.model.baseline_contracts},
        "generated_contracts": [
            {**asdict(c), "document": c.decode()} for c in self.model.generated_contracts
        ],
        "contract_source": self.contract_source,
    }


def save(self: "PreparedAnalysis", path: Path) -> None:
    data = self.to_dict()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == ".json":
        # Explicit compatibility export for existing consumers.
        path.write_text(json.dumps(data, indent=2) + "\n")
        return
    if path.exists():
        raise ValueError("Prepared bundle already exists; choose a new output directory")
    with tempfile.TemporaryDirectory(prefix=".maze-prepared-", dir=path.parent) as temporary:
        staging = Path(temporary) / "bundle"
        staging.mkdir()
        modules = {}
        for name, keys in MODULES.items():
            content = (json.dumps({key: data.pop(key) for key in keys}, indent=2) + "\n").encode()
            filename = name + ".json"
            (staging / filename).write_bytes(content)
            modules[name] = {"path": filename, "sha256": hashlib.sha256(content).hexdigest()}
        data["modules"] = modules
        generated_files = {}
        if self.model.generated_contracts:
            (staging / "openapi").mkdir()
        for contract in self.model.generated_contracts:
            filename = "openapi/" + hashlib.sha256(contract.service.encode()).hexdigest() + ".json"
            content = (json.dumps(contract.decode(), indent=2) + "\n").encode()
            (staging / filename).write_bytes(content)
            generated_files[contract.service] = {
                "path": filename,
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        data["openapi"] = generated_files
        (staging / "manifest.json").write_text(json.dumps(data, indent=2) + "\n")
        staging.rename(path)


def read_bundle(path: Path) -> dict[str, Any]:
    """Verify every module before passing its schema to the typed codec."""
    data = json.loads((path / "manifest.json").read_text() if path.is_dir() else path.read_text())
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("Unsupported preparation schema; rerun preparation")
    if not path.is_dir():
        return data
    modules = data.pop("modules", None)
    generated_files = data.pop("openapi", None)
    if not isinstance(modules, dict) or set(modules) != set(MODULES):
        raise ValueError("Prepared module inventory is incomplete or unknown")
    for name, keys in MODULES.items():
        entry = modules[name]
        filename = name + ".json"
        if not isinstance(entry, dict) or entry.get("path") != filename:
            raise ValueError("Invalid prepared module path")
        module_path = path / filename
        if module_path.is_symlink():
            raise ValueError("Prepared modules must not be symbolic links")
        content = module_path.read_bytes()
        if hashlib.sha256(content).hexdigest() != entry.get("sha256"):
            raise ValueError(f"Prepared module checksum changed: {name}")
        module = json.loads(content)
        if not isinstance(module, dict) or set(module) != set(keys) or set(module) & set(data):
            raise ValueError(f"Prepared module fields are inconsistent: {name}")
        data.update(module)
    expected = {c["service"]: c["document"] for c in data["generated_contracts"]}
    if not isinstance(generated_files, dict) or set(generated_files) != set(expected):
        raise ValueError("Generated OpenAPI file inventory is inconsistent")
    for service, schema in expected.items():
        filename = "openapi/" + hashlib.sha256(service.encode()).hexdigest() + ".json"
        entry = generated_files[service]
        if not isinstance(entry, dict) or entry.get("path") != filename:
            raise ValueError("Invalid generated OpenAPI file path")
        file = path / filename
        if file.is_symlink() or not file.resolve().is_relative_to(path.resolve()):
            raise ValueError("Generated OpenAPI file escapes bundle")
        content = file.read_bytes()
        if (
            hashlib.sha256(content).hexdigest() != entry.get("sha256")
            or json.loads(content) != schema
        ):
            raise ValueError("Generated OpenAPI file disagrees with contract module")
    return data


def load(path: Path, target: Path, baseline: Path | None = None) -> "PreparedAnalysis":
    from orchestrator.pipeline.preparation import (
        RULES,
        PreparedAnalysis,
        application_model,
        contained,
    )

    data = read_bundle(path)
    if data["schema_version"] != SCHEMA_VERSION:
        raise ValueError("Unsupported preparation schema; rerun preparation")
    if data["toolchain"] != dict(tool_versions()):
        raise ValueError("Prepared toolchain changed; rerun preparation")
    target = target.resolve()
    baseline = baseline.resolve() if baseline is not None else None
    if (data["baseline_fingerprint"] is not None) != (baseline is not None):
        raise ValueError("Supply the same baseline used during preparation")
    cache = ExtractionCache(target)
    if data["deployment_context"] is not None:
        from orchestrator.core.deployment import load_context

        cache.deployment_context = load_context(
            target, target / data["deployment_context"]["manifest"]
        )
        if cache.deployment_context.metadata() != data["deployment_context"]:
            raise ValueError("Prepared deployment context changed; rerun preparation")
    cache.architecture = (
        architecture_from_dict(data["architecture"]) if data["architecture"] is not None else None
    )
    cache.use_code2dfd = cache.architecture is not None
    for rule, findings in data["scans"].items():
        if rule not in RULES:
            raise ValueError("Unknown prepared rule")
        cache.scans[rule] = SemgrepScan(
            tuple(
                SemgrepFinding(
                    path=contained(target, f["path"]),
                    line=f["line"],
                    message=f["message"],
                    severity=Severity(f["severity"]),
                    check_id=f["check_id"],
                )
                for f in findings
            )
        )
    if set(cache.scans) != set(RULES) - {"graph-rules.yml"}:
        raise ValueError("Prepared scan set is incomplete")
    cache.maven[target] = tuple(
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
    cache.rest = RestExtraction(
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

    cache.resilience = tuple(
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
    cache.rest = RestExtraction(
        cache.rest.operations,
        cache.rest.coverage,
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

    cache.buf = BufFacts(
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
    cache.protobuf = bundle_from_dict(data["protobuf"])
    for operation in cache.rest.operations:
        contained(target, operation.file)
    for contract in cache.protobuf.contracts:
        contained(target, contract.file)
    cache.spec_coverage[target] = tuple(
        CoverageIssue(
            CoverageReason(c["reason"]),
            c["file"],
            c["line"],
            c["detail"],
            c.get("column", 0),
            c.get("call_name"),
        )
        for c in data["contract_coverage"]
    )
    baseline_coverage = tuple(
        CoverageIssue(
            CoverageReason(c["reason"]),
            c["file"],
            c["line"],
            c["detail"],
            c.get("column", 0),
            c.get("call_name"),
        )
        for c in data["baseline_contract_coverage"]
    )
    if baseline_coverage and baseline is None:
        raise ValueError("Prepared baseline contract coverage lacks a baseline")
    for field, specs_field in (("spec_paths", "specs"), ("baseline_spec_paths", "baseline_specs")):
        paths = data[field]
        if not isinstance(paths, dict) or set(paths) != set(data[specs_field]):
            raise ValueError("Prepared contract path inventory does not match contracts")
        for entries in paths.values():
            if not isinstance(entries, list) or not all(
                isinstance(path, str)
                and path
                and not Path(path).is_absolute()
                and ".." not in Path(path).parts
                for path in entries
            ):
                raise ValueError("Prepared contract paths must be repository-relative")
    cache.spec_paths[target] = {s: tuple(paths) for s, paths in data["spec_paths"].items()}
    cache.specs[target] = data["specs"]
    if baseline is not None:
        cache.spec_coverage[baseline] = baseline_coverage
        cache.specs[baseline] = data["baseline_specs"]
        cache.spec_paths[baseline] = {
            s: tuple(paths) for s, paths in data["baseline_spec_paths"].items()
        }
    graph: nx.DiGraph = nx.DiGraph()
    graph.add_nodes_from(data["graph"]["nodes"])
    graph.add_edges_from(data["graph"]["edges"])
    graph.graph["unresolved_calls"] = tuple(
        UnresolvedCall(Path(call["file"]), call["line"]) for call in data["graph"]["unresolved"]
    )
    calls = tuple(
        ServiceCall(
            c["source"],
            c["destination"],
            Path(c["file"]),
            c["line"],
            c["check_id"],
            CommunicationKind(c["communication"]),
            ExecutionCondition(c["condition"]),
        )
        for c in data["calls"]
    )
    for call in calls:
        contained(target, call.file.as_posix())
    graph.graph["capabilities"] = capabilities
    graph.graph["coverage"] = tuple(
        CoverageIssue(
            CoverageReason(c["reason"]),
            c["file"],
            c["line"],
            c["detail"],
            c.get("column", 0),
            c.get("call_name"),
        )
        for c in data["coverage"]
    )
    graph.graph["calls"] = calls
    cache.graph = graph
    services = tuple(Service(s["name"], s["root"]) for s in data["services"])
    for service in services:
        contained(target, service.root)
    names = {service.name for service in services}
    expected_capabilities = {
        (s.name, check_id) for s in services for check_id in EXTRACTION_CHECK_IDS
    }
    actual_capabilities = {(c.service, c.check_id) for c in capabilities}
    if (
        actual_capabilities != expected_capabilities
        or len(actual_capabilities) != len(capabilities)
        or any(c.adapter != "java-source" for c in capabilities)
    ):
        raise ValueError("Prepared extraction capability inventory is inconsistent")
    if len(names) != len(services) or set(graph.nodes) != names:
        raise ValueError("Prepared service inventory is inconsistent")
    if not set(data["affected"]).issubset(names):
        raise ValueError("Prepared affected services are unknown")
    for call in calls:
        if call.file.is_absolute() or call.line < 1 or not call.check_id:
            raise ValueError("Invalid prepared call location")
        if owner(call.file.as_posix(), services) != call.source:
            raise ValueError("Prepared call ownership is inconsistent")
        if call.source not in names or (
            call.destination is not None and call.destination not in names
        ):
            raise ValueError("Prepared call references an unknown service")
    for operation in operations:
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
            or type(operation.request_body_known) is not bool
            or operation.request_body_known != (operation.request_present is not None)
        ):
            raise ValueError("Invalid prepared REST request fact")
    structural: tuple[
        HttpClientBinding | JavaController | JavaEndpoint | JavaLoopCall | JavaPayload, ...
    ] = (
        *clients,
        *controllers,
        *endpoints,
        *loops,
        *payloads,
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
    for operation in cache.rest.operations:
        if (
            Path(operation.file).is_absolute()
            or owner(operation.file, services) != operation.source
        ):
            raise ValueError("Prepared REST ownership is inconsistent")
        if operation.destination is not None and operation.destination not in names:
            raise ValueError("Prepared REST destination is unknown")
    for image in cache.buf.images:
        if image.service not in names:
            raise ValueError("Prepared Buf service is unknown")
        service_root = next(service.root for service in services if service.name == image.service)
        for file, source_name in zip(image.files, image.source_names, strict=True):
            contained(target, file)
            if proto_source_path(Path(file).relative_to(service_root)).as_posix() != source_name:
                raise ValueError("Prepared Buf source mapping is inconsistent")
            if owner(file, services) != image.service:
                raise ValueError("Prepared Buf ownership is inconsistent")
    if cache.buf.baseline_images and baseline is None:
        raise ValueError("Prepared baseline protobuf descriptors lack a baseline")
    if baseline is not None:
        from orchestrator.core.services import discover_services

        baseline_services = discover_services(baseline)
        for image in cache.buf.baseline_images:
            for file in image.files:
                contained(baseline, file)
                if owner(file, baseline_services) != image.service:
                    raise ValueError("Prepared baseline Buf ownership is inconsistent")
    for contract in cache.protobuf.contracts:
        if Path(contract.file).is_absolute() or owner(contract.file, services) != contract.owner:
            raise ValueError("Prepared protobuf ownership is inconsistent")
    edges = {(c.source, c.destination) for c in calls if c.destination is not None}
    unresolved = tuple(UnresolvedCall(c.file, c.line) for c in calls if c.destination is None)
    if set(graph.edges) != edges or graph.graph["unresolved_calls"] != unresolved:
        raise ValueError("Prepared graph disagrees with call provenance")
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
    cache.java_inputs = tuple(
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
    cache.java_services = services
    cache.java_fingerprint = tuple(i.fingerprint for i in cache.java_inputs)
    prepared = PreparedAnalysis(
        cache,
        replace(application_model(cache, services, baseline), generated_contracts=generated),
        tuple(data["affected"]),
        tuple(data["changes"]) if data["changes"] is not None else None,
        data["source_fingerprint"],
        data["baseline_fingerprint"],
        data["rule_fingerprint"],
        baseline,
        data["sample"],
        data["source_revision"],
        ContractSource(data["contract_source"]),
    )
    prepared.verify()
    return prepared
