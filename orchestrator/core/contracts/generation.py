"""Offline provider schemas from explicitly owned compiled Spring/JAX-RS inputs."""

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orchestrator.core.application import ContractDocument
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.services import Service, owner
from orchestrator.core.integrations.autooas import (
    AutoOasOperation,
    generate_autooas,
    parse_operations,
    source_files,
)
from orchestrator.core.source import source_identity
from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.execution import execution_scope, ordered_map
from orchestrator.core.tooling.toolchain import run_tool, tool_versions

if TYPE_CHECKING:
    from orchestrator.core.analysis.cache import ExtractionCache


class ContractSource(StrEnum):
    AUTO = "auto"
    DECLARED = "declared"
    GENERATED = "generated"


class GenerationEngine(StrEnum):
    SMALLRYE = "smallrye"
    AUTOOAS = "autooas"


class GenerationSelection(StrEnum):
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
    engine: GenerationEngine = GenerationEngine.SMALLRYE
    profile: str = "default"
    coverage: tuple[str, ...] = ()
    selection: GenerationSelection = GenerationSelection.MANIFEST
    operations: tuple[AutoOasOperation, ...] = ()

    def decode(self) -> dict[str, Any]:
        value = json.loads(self.document)
        if not isinstance(value, dict):
            raise ValueError("Generated OpenAPI document must be an object")
        return value


def input_identity(root: Path, relative: str, *, suffix: str = ".class") -> GenerationInput:
    """Bind bytecode inputs without executing builds or resolving remote dependencies."""
    if (
        not isinstance(relative, str)
        or Path(relative).is_absolute()
        or ".." in Path(relative).parts
    ):
        raise ValueError("OpenAPI inputs must be source-relative paths without traversal")
    path = root / relative
    if not path.resolve().is_relative_to(root) or path.is_symlink() or not path.exists():
        raise ValueError("OpenAPI input must exist inside the source checkout")
    digest = hashlib.sha256()
    if path.is_dir():
        files = sorted(path.rglob("*"))
        classes = [p for p in files if p.is_file() and p.suffix == suffix]
        if any(p.is_symlink() for p in files) or not classes:
            raise ValueError("OpenAPI input directory is empty or contains symbolic links")
        for file in classes:
            digest.update(file.relative_to(path).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(file.read_bytes()).digest())
    else:
        digest.update(path.read_bytes())
    return GenerationInput(relative, digest.hexdigest())


def generation_coverage(contract: GeneratedContract) -> CoverageIssue:
    if contract.engine is GenerationEngine.AUTOOAS:
        return CoverageIssue(
            CoverageReason.UNSUPPORTED,
            contract.manifest.path,
            1,
            f"{contract.service}: AutoOAS {contract.framework} source schema is bounded. "
            f"Profile {contract.profile} and deployment context are explicitly selected. "
            "Source-only/no-classpath analysis does not establish runtime registration, "
            "external dependency types, custom serializers or complete response behavior. "
            "Provider drift compares supported positive operations and qualified scalar JSON response declarations; complete schemas, runtime behavior and agreement are not checked. "
            + " ".join(contract.coverage).replace(
                "declared/generated agreement is not checked.",
                "The generator does not compare declared contracts; MAZE checks supported positive operation drift separately.",
            ),
        )
    return CoverageIssue(
        CoverageReason.UNSUPPORTED,
        contract.manifest.path,
        1,
        f"{contract.service}: SmallRye {contract.framework} annotation schema is bounded. "
        "Compiled inputs are fingerprinted; correspondence to source/build description is not verified. "
        "Runtime registration, profiles, filters, model readers, enum values and custom serializers "
        "are not executed or established. Context path is explicitly supplied. "
        "Provider drift abstains without established compiled-input/source correspondence; schemas and complete agreement are not checked.",
    )


def generation_requests(
    root: Path, services: tuple[Service, ...], manifest_path: Path
) -> tuple[GenerationInput, tuple[GenerationRequest, ...]]:
    manifest_path = manifest_path.resolve()
    if not manifest_path.is_relative_to(root):
        raise ValueError("Generation manifest must be inside the source checkout")
    manifest = input_identity(root, manifest_path.relative_to(root).as_posix())
    value = json.loads(manifest_path.read_text())
    if (
        not isinstance(value, dict)
        or type(value.get("schema_version")) is not int
        or value.get("schema_version") != 1
        or not isinstance(value.get("services"), dict)
        or not value["services"]
    ):
        raise ValueError("Expected generation schema 1 and a nonempty services mapping")
    names = {s.name for s in services}
    requests = []
    for service, config in sorted(value["services"].items()):
        if service not in names or not isinstance(config, dict):
            raise ValueError("Generation must name a discovered service")
        engine = GenerationEngine(config.get("generator", "smallrye"))
        framework = config.get("framework")
        sources = config.get("sources" if engine is GenerationEngine.AUTOOAS else "classes")
        dependencies = config.get("dependencies", [])
        preparation = config.get("preparation")
        context = config.get("context_path")
        profile = config.get("profile", "default")
        if framework not in {"spring", "quarkus"}:
            raise ValueError("Generation framework must be spring or quarkus")
        if (
            not isinstance(sources, list)
            or not sources
            or not isinstance(dependencies, list)
            or not all(isinstance(p, str) for p in [*sources, *dependencies])
            or len(set([*sources, *dependencies])) != len(sources) + len(dependencies)
            or not isinstance(preparation, str)
            or not preparation.strip()
            or not isinstance(context, str)
            or not re.fullmatch(r"/[A-Za-z0-9._~!&'()*+,;=:@%/-]*", context)
            or context.startswith("//")
            or not isinstance(profile, str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]+", profile)
        ):
            raise ValueError(
                "Generation requires unique inputs, preparation and literal context/profile"
            )
        if engine is GenerationEngine.AUTOOAS:
            if dependencies or "classes" in config:
                raise ValueError(
                    "Source-only AutoOAS does not accept compiled target inputs/dependencies"
                )
            for relative in sources:
                input_identity(root, relative, suffix=".java")
                path = root / relative
                if not path.is_dir() and path.suffix != ".java":
                    raise ValueError("AutoOAS sources must be Java files or directories")
                files = tuple(path.rglob("*.java")) if path.is_dir() else (path,)
                if any(owner(p.relative_to(root).as_posix(), services) != service for p in files):
                    raise ValueError("AutoOAS source files must belong to their declared service")
        else:
            if "sources" in config or profile != "default":
                raise ValueError(
                    "SmallRye requires compiled inputs and does not select source profiles"
                )
            for relative in sources:
                if owner(relative, services) != service:
                    raise ValueError("Compiled classes must belong to their declared service")
                if not (root / relative).is_dir() and Path(relative).suffix != ".jar":
                    raise ValueError("Classes must be class directories or jars")
            if any(not (root / p).is_file() or Path(p).suffix != ".jar" for p in dependencies):
                raise ValueError("Dependencies must be local jars")
            for relative in [*sources, *dependencies]:
                input_identity(root, relative)
        requests.append(
            GenerationRequest(
                service,
                engine,
                framework,
                tuple(sources),
                tuple(dependencies),
                preparation,
                context,
                profile,
            )
        )
    return manifest, tuple(requests)


def _controller_coverage(
    cache: "ExtractionCache", providers: set[str]
) -> tuple[CoverageIssue, ...]:
    return (
        tuple(
            CoverageIssue(
                CoverageReason.UNSUPPORTED_SOURCE,
                controller.file,
                controller.line,
                "Native controller inventory has no directly recovered operations; inherited or programmatic registration remains bounded.",
            )
            for controller in cache.rest.controllers
            if controller.service not in providers
        )
        if cache.rest
        else ()
    )


def selected_generation_requests(
    root: Path, services: tuple[Service, ...], cache: "ExtractionCache"
) -> tuple[GenerationInput | None, tuple[GenerationRequest, ...], tuple[CoverageIssue, ...]]:
    """Derive requests only from reviewed deployment and owned source selections."""
    from orchestrator.core.discovery.config import read_config
    from orchestrator.core.discovery.resolution import expand

    providers = {e.service for e in cache.rest.endpoints} if cache.rest else set()
    candidates = providers | ({c.service for c in cache.rest.controllers} if cache.rest else set())
    requests = []
    coverage = []
    context = cache.deployment_context
    inputs = {i.service: i for i in cache.java_inputs or ()}
    for service in services:
        if service.name not in candidates:
            continue
        selection = context.service_for(root / service.root) if context else None
        source = inputs.get(service.name)
        detail = "AutoOAS requires reviewed framework/profile/prefix and owned Java sources; supply --generate-openapi or --deployment-context."
        if selection is None or source is None or not source.sources:
            if service.name in providers:
                coverage.append(
                    CoverageIssue(CoverageReason.MISSING_GENERATION_INPUT, service.root, 0, detail)
                )
            continue
        config = read_config(root / service.root, cache=cache)
        key = (
            "quarkus.http.root-path"
            if selection.framework == "quarkus"
            else "server.servlet.context-path"
        )
        prefix = expand(config, config.get(key, "/"))
        other_prefixes = (
            ("quarkus.rest.path", "quarkus.resteasy.path", "quarkus.resteasy-reactive.path")
            if selection.framework == "quarkus"
            else ("spring.mvc.servlet.path", "spring.webflux.base-path")
        )
        if (
            prefix is None
            or not re.fullmatch(r"/[A-Za-z0-9._~!&'()*+,;=:@%/-]*", prefix)
            or prefix.startswith("//")
            or any(config.get(k, "/") != "/" for k in other_prefixes)
        ):
            coverage.append(
                CoverageIssue(
                    CoverageReason.MISSING_GENERATION_INPUT,
                    service.root,
                    0,
                    "AutoOAS deployment prefix is unresolved or composed; supply an explicit generation manifest.",
                )
            )
            continue
        requests.append(
            GenerationRequest(
                service.name,
                GenerationEngine.AUTOOAS,
                selection.framework,
                tuple(i.path for i in source.sources),
                (),
                "Reviewed deployment and owned Java source inputs; no target build or execution",
                prefix,
                selection.profile,
            )
        )
    manifest = input_identity(root, context.manifest) if context else None
    return (
        manifest,
        tuple(requests),
        (
            *coverage,
            *_controller_coverage(cache, providers | {request.service for request in requests}),
        ),
    )


def generation_selection_coverage(
    services: tuple[Service, ...], generated_services: frozenset[str], cache: "ExtractionCache"
) -> tuple[CoverageIssue, ...]:
    if cache.generation_manifest is None:
        return selected_generation_requests(cache.target, services, cache)[2]
    providers = {e.service for e in cache.rest.endpoints} if cache.rest else set()
    return (
        *tuple(
            CoverageIssue(
                CoverageReason.MISSING_GENERATION_INPUT,
                s.root,
                0,
                "Provider is absent from explicit generation selection; declared documentation and native witnesses remain partial evidence.",
            )
            for s in services
            if s.name in providers - generated_services
        ),
        *_controller_coverage(cache, providers | set(generated_services)),
    )


def verify_generation_context(
    root: Path,
    services: tuple[Service, ...],
    requests: tuple[GenerationRequest, ...],
    cache: "ExtractionCache | None",
) -> None:
    from orchestrator.core.discovery.config import read_config
    from orchestrator.core.discovery.resolution import expand

    if cache is None or cache.deployment_context is None:
        return
    context = cache.deployment_context
    context.verify()
    roots = {s.name: root / s.root for s in services}
    for request in requests:
        selection = context.service_for(roots[request.service])
        if selection is None or (request.profile, request.framework) != (
            selection.profile,
            selection.framework,
        ):
            raise ValueError("Generated provider and deployment profile selections disagree")
        config = read_config(roots[request.service], cache=cache)
        key = (
            "quarkus.http.root-path"
            if selection.framework == "quarkus"
            else "server.servlet.context-path"
        )
        prefix = expand(config, config.get(key, "/"))
        if prefix.rstrip("/") != request.context_path.rstrip("/"):
            raise ValueError("Generated provider and selected HTTP context paths disagree")


async def generate_contracts(
    root: Path,
    services: tuple[Service, ...],
    manifest_path: Path | None,
    *,
    cache: "ExtractionCache | None" = None,
) -> tuple[GeneratedContract, ...]:
    root = root.resolve()
    manifest: GenerationInput | None
    selection = GenerationSelection.MANIFEST
    if manifest_path is not None:
        manifest, requests = generation_requests(root, services, manifest_path)
    elif cache is not None:
        selection = GenerationSelection.DEPLOYMENT
        manifest, requests, _ = selected_generation_requests(root, services, cache)
        if manifest is None:
            return ()
    else:
        raise ValueError("Generation requires reviewed inputs")
    verify_generation_context(root, services, requests, cache)

    async def generate(request: GenerationRequest) -> GeneratedContract:
        paths = (*request.sources, *request.dependencies)
        suffix = ".java" if request.engine is GenerationEngine.AUTOOAS else ".class"
        identities = tuple(input_identity(root, p, suffix=suffix) for p in paths)
        coverage: tuple[str, ...] = ()
        operations: tuple[AutoOasOperation, ...] = ()
        if request.engine is GenerationEngine.AUTOOAS:
            generated = await generate_autooas(
                root, request.sources, request.framework, request.context_path, request.profile
            )
            schema = json.loads(generated.document)
            coverage = generated.coverage
            operations = generated.operations
        else:
            output = await run_tool(
                "smallrye",
                request.framework,
                str(len(request.sources)),
                *(str(root / p) for p in paths),
            )
            try:
                schema = json.loads(output)
            except ValueError as exc:
                raise ScanError("SmallRye returned malformed OpenAPI") from exc
            if not isinstance(schema, dict):
                raise ScanError("SmallRye returned malformed OpenAPI")
            schema["servers"] = [{"url": request.context_path.rstrip("/") or "/"}]
        if (
            not isinstance(schema, dict)
            or not str(schema.get("openapi", "")).startswith("3.")
            or not isinstance(schema.get("paths"), dict)
            or not schema["paths"]
        ):
            raise ScanError(f"{request.engine} returned no supported OpenAPI operations")
        schema.setdefault("info", {"title": request.service, "version": "generated"})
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
            dict(tool_versions())[request.engine],
            request.engine,
            request.profile,
            coverage,
            selection,
            operations,
        )

    with execution_scope(cache.execution if cache is not None else None):
        return await ordered_map(generate, requests)


def verify_generated(
    root: Path,
    contracts: tuple[GeneratedContract, ...],
    services: tuple[Service, ...],
    *,
    cache: "ExtractionCache | None" = None,
) -> None:
    if len({c.service for c in contracts}) != len(contracts):
        raise ValueError("Duplicate generated contract owner")
    if not contracts:
        return
    from orchestrator.core.analysis.cache import ExtractionCache
    from orchestrator.core.java.extraction import source_witness_facts

    identity = source_identity(root)
    witness_cache = cache if cache is not None else ExtractionCache(root)
    files = frozenset(
        o.file for c in contracts if c.engine is GenerationEngine.AUTOOAS for o in c.operations
    )
    facts = None
    for contract in contracts:
        if contract.selection is GenerationSelection.DEPLOYMENT:
            if cache is None:
                raise ValueError("Deployment-derived generation lacks reviewed context")
            manifest, requests, _ = selected_generation_requests(root, services, cache)
        else:
            manifest, requests = generation_requests(root, services, root / contract.manifest.path)
        verify_generation_context(root, services, requests, cache)
        request = next((r for r in requests if r.service == contract.service), None)
        if (
            request is None
            or contract.manifest != manifest
            or contract.engine is not request.engine
            or contract.framework != request.framework
            or contract.preparation != request.preparation
            or contract.context_path != request.context_path
            or contract.profile != request.profile
            or tuple(i.path for i in contract.inputs) != (*request.sources, *request.dependencies)
            or contract.generator != dict(tool_versions())[request.engine]
        ):
            raise ValueError("Generated contract provenance disagrees with its manifest/tool")
        if request.engine is GenerationEngine.AUTOOAS:
            if not contract.coverage or not all(
                isinstance(c, str) and c.strip() for c in contract.coverage
            ):
                raise ValueError("Generated AutoOAS evidence lacks coverage")
            parse_operations(
                [asdict(o) for o in contract.operations],
                source_files(root, request.sources),
                contract.decode(),
            )
            if any(
                owner(o.file, services) != contract.service
                or o.line > len((root / o.file).read_text().splitlines())
                for o in contract.operations
            ):
                raise ValueError("Generated operation source is not owned by its provider")
            if facts is None:
                facts = source_witness_facts(root, services, files, witness_cache)
            for operation in contract.operations:
                methods = [
                    m
                    for m in facts.source_methods
                    if (m.file, m.line, m.declaring_type.replace("$", "."))
                    == (operation.file, operation.line, operation.declaring_type.replace("$", "."))
                ]
                signature = operation.method_signature
                parameters = signature.partition("(")[2].removesuffix(")")
                arity = len(parameters.split(",")) if parameters else 0
                if not any(
                    signature.split("(", 1)[0] == method.name
                    and arity == method.parameter_count
                    and (
                        method.signature is None
                        or method.signature.replace("$", ".") == signature.replace("$", ".")
                    )
                    for method in methods
                ):
                    raise ValueError(
                        "Generated operation witness disagrees with its qualified source method"
                    )
        elif contract.coverage:
            raise ValueError("SmallRye evidence contains unknown generator metadata")
        elif contract.operations:
            raise ValueError("SmallRye evidence cannot claim source witnesses")
        suffix = ".java" if request.engine is GenerationEngine.AUTOOAS else ".class"
        if any(input_identity(root, i.path, suffix=suffix) != i for i in contract.inputs):
            raise ValueError("Generated OpenAPI input changed; rerun preparation")
        schema = contract.decode()
        if (
            not isinstance(schema.get("paths"), dict)
            or not schema["paths"]
            or not str(schema.get("openapi", "")).startswith("3.")
        ):
            raise ValueError("Invalid generated OpenAPI document")
    if source_identity(root) != identity:
        raise ValueError("Generated OpenAPI source changed during verification")
