"""Source-derived provider contracts; target builds and bytecode are never inputs."""

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orchestrator.core.application import ContractDocument
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.services import Service, owner
from orchestrator.core.integrations.autooas import (
    AutoOasDocument,
    AutoOasInput,
    AutoOasOperation,
    generate_autooas_batch,
)
from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.execution import execution_scope
from orchestrator.core.tooling.toolchain import tool_versions

if TYPE_CHECKING:
    from orchestrator.core.analysis.cache import ExtractionCache
    from orchestrator.core.discovery.inventory import ProjectInventory


class ContractSource(StrEnum):
    AUTO = "auto"
    DECLARED = "declared"
    GENERATED = "generated"


class GenerationEngine(StrEnum):
    AUTOOAS = "autooas"


class GenerationSelection(StrEnum):
    SOURCE = "source"
    MANIFEST = "manifest"
    DEPLOYMENT = "deployment"


@dataclass(frozen=True, slots=True)
class GenerationRequest:
    service: str
    engine: GenerationEngine
    framework: str
    sources: tuple[str, ...]
    dependencies: tuple[str, ...]
    preparation: str
    context_path: str
    profile: str


@dataclass(frozen=True, slots=True)
class GenerationInput:
    path: str
    sha256: str


@dataclass(frozen=True, slots=True)
class GeneratedContract:
    service: str
    framework: str
    document: str
    inputs: tuple[GenerationInput, ...]
    manifest: GenerationInput
    preparation: str
    context_path: str
    generator: str
    engine: GenerationEngine = GenerationEngine.AUTOOAS
    profile: str = "default"
    coverage: tuple[str, ...] = ()
    selection: GenerationSelection = GenerationSelection.SOURCE
    operations: tuple[AutoOasOperation, ...] = ()

    def decode(self) -> dict[str, Any]:
        value = json.loads(self.document)
        if not isinstance(value, dict):
            raise ValueError("Generated OpenAPI document must be an object")
        return value


def input_identity(root: Path, relative: str, *, suffix: str = ".java") -> GenerationInput:
    if (
        not isinstance(relative, str)
        or Path(relative).is_absolute()
        or ".." in Path(relative).parts
    ):
        raise ValueError("OpenAPI inputs must be source-relative paths without traversal")
    path = root / relative
    if not path.resolve().is_relative_to(root) or path.is_symlink() or not path.exists():
        raise ValueError("OpenAPI input must exist inside the captured source")
    digest = hashlib.sha256()
    files = sorted(path.rglob(f"*{suffix}")) if path.is_dir() else [path]
    if not files:
        raise ValueError("OpenAPI source input is empty")
    for file in files:
        if file.is_symlink():
            raise ValueError("Symbolic links are not supported in OpenAPI inputs")
        digest.update(file.relative_to(root).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(file.read_bytes()).digest())
    return GenerationInput(relative, digest.hexdigest())


def generation_coverage(contract: GeneratedContract) -> CoverageIssue:
    return CoverageIssue(
        CoverageReason.UNSUPPORTED,
        contract.manifest.path,
        1,
        f"{contract.service}: AutoOAS {contract.framework} source schema is bounded. "
        "Source analysis does not establish runtime registration, external dependency types, "
        "custom serializers or complete response behavior. " + " ".join(contract.coverage),
    )


def generation_requests(
    root: Path, services: tuple[Service, ...], manifest_path: Path
) -> tuple[GenerationInput, tuple[GenerationRequest, ...]]:
    """Read source selections used by static regression fixtures."""
    manifest_path = manifest_path.resolve()
    if not manifest_path.is_relative_to(root):
        raise ValueError("Generation manifest must be inside the captured source")
    manifest = input_identity(root, manifest_path.relative_to(root).as_posix())
    value = json.loads(manifest_path.read_text())
    if (
        not isinstance(value, dict)
        or value.get("schema_version") != 1
        or not isinstance(value.get("services"), dict)
    ):
        raise ValueError("Invalid source contract selection")
    known = {service.name for service in services}
    requests = []
    for service, config in value["services"].items():
        if service not in known or not isinstance(config, dict):
            raise ValueError("Source contract selection has unknown service")
        if (
            config.get("generator", "autooas") != "autooas"
            or "classes" in config
            or config.get("dependencies")
        ):
            raise ValueError("Provider analysis accepts Java source only")
        framework = config.get("framework")
        sources = config.get("sources")
        context = config.get("context_path", "/")
        profile = config.get("profile", "default")
        if (
            framework not in {"spring", "quarkus"}
            or not isinstance(sources, list)
            or not sources
            or not all(isinstance(p, str) for p in sources)
        ):
            raise ValueError("Provider selection requires framework and Java sources")
        if (
            not isinstance(context, str)
            or not re.fullmatch(r"/[A-Za-z0-9._~!&'()*+,;=:@%/-]*", context)
            or context.startswith("//")
            or not isinstance(profile, str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]+", profile)
        ):
            raise ValueError("Provider selection requires literal context and profile")
        for relative in sources:
            input_identity(root, relative)
            path = root / relative
            files = tuple(path.rglob("*.java")) if path.is_dir() else (path,)
            if any(
                p.suffix != ".java" or owner(p.relative_to(root).as_posix(), services) != service
                for p in files
            ):
                raise ValueError("Provider sources must belong to the selected service")
        requests.append(
            GenerationRequest(
                service,
                GenerationEngine.AUTOOAS,
                framework,
                tuple(sources),
                (),
                "Captured Java source; no target build or execution",
                context,
                profile,
            )
        )
    return manifest, tuple(requests)


def selected_generation_requests(
    root: Path,
    services: tuple[Service, ...],
    cache: "ExtractionCache",
    *,
    inventory: "ProjectInventory",
    configuration: Mapping[str, dict[str, str]],
) -> tuple[GenerationInput | None, tuple[GenerationRequest, ...], tuple[CoverageIssue, ...]]:
    from orchestrator.core.discovery.property_resolution import property_value
    from orchestrator.core.discovery.resolution import expand

    modules = {module.root: module for module in inventory.modules}
    inputs = {item.service: item for item in cache.java_inputs or ()}
    candidates = {endpoint.service for endpoint in cache.rest.endpoints} if cache.rest else set()
    requests = []
    coverage = (
        [
            CoverageIssue(
                CoverageReason.UNSUPPORTED_SOURCE,
                controller.file,
                controller.line,
                "Native controller inventory has no directly recovered operations; inherited or programmatic registration remains bounded.",
            )
            for controller in cache.rest.controllers
            if controller.service not in candidates
        ]
        if cache.rest
        else []
    )
    context = cache.deployment_context
    for service in services:
        if service.name not in candidates:
            continue
        selection = context.service_for(root / service.root) if context else None
        module = modules.get(service.root)
        framework = selection.framework if selection else module.framework if module else None
        source = inputs.get(service.name)
        if framework not in {"spring", "quarkus"} or source is None or not source.sources:
            coverage.append(
                CoverageIssue(
                    CoverageReason.MISSING_GENERATION_INPUT,
                    service.root,
                    0,
                    "Provider framework or owned Java sources are unresolved.",
                )
            )
            continue
        config = configuration[service.root]
        key = "quarkus.http.root-path" if framework == "quarkus" else "server.servlet.context-path"
        prefix = expand(config, property_value(config, key))
        other_prefixes = (
            ("quarkus.rest.path", "quarkus.resteasy.path", "quarkus.resteasy-reactive.path")
            if framework == "quarkus"
            else ("spring.mvc.servlet.path", "spring.webflux.base-path")
        )
        if (
            prefix is None
            or not re.fullmatch(r"/[A-Za-z0-9._~!&'()*+,;=:@%/-]*", prefix)
            or prefix.startswith("//")
            or any(property_value(config, key) != "/" for key in other_prefixes)
        ):
            coverage.append(
                CoverageIssue(
                    CoverageReason.MISSING_GENERATION_INPUT,
                    service.root,
                    0,
                    "Provider HTTP prefix is unresolved or composed; source declarations remain partial evidence.",
                )
            )
            continue
        requests.append(
            GenerationRequest(
                service.name,
                GenerationEngine.AUTOOAS,
                framework,
                tuple(item.path for item in source.sources),
                (),
                "Captured Java source; no target build or execution",
                prefix,
                selection.profile if selection else "default",
            )
        )
    identity = GenerationInput(
        ".",
        hashlib.sha256(
            json.dumps([asdict(r) for r in requests], sort_keys=True).encode()
        ).hexdigest(),
    )
    return identity, tuple(requests), tuple(coverage)


def verify_generation_context(
    root: Path,
    services: tuple[Service, ...],
    requests: tuple[GenerationRequest, ...],
    cache: "ExtractionCache | None",
) -> None:
    roots = {service.name for service in services}
    if any(request.service not in roots or request.dependencies for request in requests):
        raise ValueError("Provider inputs are not owned Java source")


async def generate_contracts(
    root: Path,
    services: tuple[Service, ...],
    manifest_path: Path | None = None,
    *,
    cache: "ExtractionCache | None" = None,
    manifest: GenerationInput | None = None,
    requests: tuple[GenerationRequest, ...] | None = None,
) -> tuple[tuple[GeneratedContract, ...], tuple[CoverageIssue, ...]]:
    root = root.resolve()
    if manifest_path is not None:
        manifest, requests = generation_requests(root, services, manifest_path)
        selection = GenerationSelection.MANIFEST
    elif cache is not None and manifest is not None and requests is not None:
        selection = (
            GenerationSelection.DEPLOYMENT
            if cache.deployment_context
            else GenerationSelection.SOURCE
        )
    else:
        raise ValueError("Provider analysis requires selected captured source facts")
    verify_generation_context(root, services, requests, cache)

    def generate(
        request: GenerationRequest,
        generated: AutoOasDocument,
        identities: tuple[GenerationInput, ...],
    ) -> GeneratedContract:
        if generated.document is None:
            raise ScanError("AutoOAS provider document is unavailable")
        schema = json.loads(generated.document)
        if (
            not isinstance(schema, dict)
            or not str(schema.get("openapi", "")).startswith("3.")
            or not isinstance(schema.get("paths"), dict)
            or not schema["paths"]
        ):
            raise ScanError("AutoOAS returned no supported OpenAPI operations")
        for operation in generated.operations:
            if owner(operation.file, services) != request.service:
                raise ScanError("Generated provider operation is not source-owned")
            methods = (
                tuple(
                    method
                    for method in cache.java.source_methods
                    if (method.file, method.line, method.declaring_type.replace("$", "."))
                    == (operation.file, operation.line, operation.declaring_type.replace("$", "."))
                )
                if cache is not None and cache.java is not None
                else ()
            )
            parameters = operation.method_signature.partition("(")[2].removesuffix(")")
            arity = len(parameters.split(",")) if parameters else 0
            if not any(
                operation.method_signature.split("(", 1)[0] == method.name
                and arity == method.parameter_count
                and (
                    method.signature is None
                    or method.signature.replace("$", ".")
                    == operation.method_signature.replace("$", ".")
                )
                for method in methods
            ):
                raise ScanError("Generated provider operation lacks a qualified source method")
        document = ContractDocument.from_schema(request.service, schema)
        assert manifest is not None
        return GeneratedContract(
            request.service,
            request.framework,
            document.document,
            identities,
            manifest,
            request.preparation,
            request.context_path,
            dict(tool_versions())["autooas"],
            profile=request.profile,
            coverage=generated.coverage,
            selection=selection,
            operations=generated.operations,
        )

    with execution_scope(cache.execution if cache is not None else None):
        identities = tuple(
            tuple(input_identity(root, path) for path in request.sources) for request in requests
        )
        documents = await generate_autooas_batch(
            root,
            tuple(
                AutoOasInput(r.sources, r.framework, r.context_path, r.profile) for r in requests
            ),
        )
        contracts = []
        unavailable = []
        for request, document, inputs in zip(requests, documents, identities, strict=True):
            if document.document is None:
                unavailable.append(
                    CoverageIssue(
                        CoverageReason.MISSING_GENERATION_INPUT,
                        manifest.path,
                        1,
                        f"{request.service}: {' '.join(document.coverage)}",
                    )
                )
            else:
                contracts.append(generate(request, document, inputs))
        return tuple(contracts), tuple(unavailable)
