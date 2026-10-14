"""Offline provider schemas from explicitly owned compiled Spring/JAX-RS inputs."""

import hashlib
import json
import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from orchestrator.core.application import ContractDocument
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.services import Service, owner
from orchestrator.core.integrations.autooas import generate_autooas
from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.toolchain import run_tool, tool_versions


class ContractSource(StrEnum):
    DECLARED = "declared"
    GENERATED = "generated"


class GenerationEngine(StrEnum):
    SMALLRYE = "smallrye"
    AUTOOAS = "autooas"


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


async def generate_contracts(
    root: Path, services: tuple[Service, ...], manifest_path: Path
) -> tuple[GeneratedContract, ...]:
    root = root.resolve()
    manifest, requests = generation_requests(root, services, manifest_path)
    result = []
    for request in requests:
        paths = (*request.sources, *request.dependencies)
        suffix = ".java" if request.engine is GenerationEngine.AUTOOAS else ".class"
        identities = tuple(input_identity(root, p, suffix=suffix) for p in paths)
        coverage: tuple[str, ...] = ()
        if request.engine is GenerationEngine.AUTOOAS:
            generated = await generate_autooas(
                root, request.sources, request.framework, request.context_path, request.profile
            )
            schema = json.loads(generated.document)
            coverage = generated.coverage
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
        result.append(
            GeneratedContract(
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
            )
        )
    return tuple(result)


def verify_generated(
    root: Path, contracts: tuple[GeneratedContract, ...], services: tuple[Service, ...]
) -> None:
    if len({c.service for c in contracts}) != len(contracts):
        raise ValueError("Duplicate generated contract owner")
    for contract in contracts:
        manifest, requests = generation_requests(root, services, root / contract.manifest.path)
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
        elif contract.coverage:
            raise ValueError("SmallRye evidence contains unknown generator metadata")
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
