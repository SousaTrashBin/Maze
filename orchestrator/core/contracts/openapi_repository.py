"""Load existing contracts with explicit or unambiguous service ownership."""

import json
import re
from pathlib import Path
from typing import Any

import yaml

from orchestrator.core.analysis.base_validator import TargetPath
from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.compose import read_compose
from orchestrator.core.discovery.config import read_config
from orchestrator.core.discovery.deployment import current_context
from orchestrator.core.discovery.resolution import ServiceResolver
from orchestrator.core.discovery.services import Service, discover_services, owner, service_aliases
from orchestrator.core.yaml_input import BoundedYamlLoader

NAMES = {
    f"{name}.{extension}"
    for name in ("openapi", "swagger")
    for extension in ("json", "yaml", "yml")
}
_GENERATED = re.compile(r"^(.+)[_-](?:openapi|swagger)\.(?:json|ya?ml)$", re.IGNORECASE)
_IGNORED = {".git", ".github", "node_modules", ".venv", "tests", "test"}


class _OpenApiLoader(BoundedYamlLoader):
    """OpenAPI date examples are JSON strings, not Python datetime objects."""

    def timestamp(self, node: yaml.ScalarNode) -> str:
        return self.construct_scalar(node)


_OpenApiLoader.add_constructor("tag:yaml.org,2002:timestamp", _OpenApiLoader.timestamp)


class UnsupportedOpenApiVersion(ValueError):
    """A well-formed Swagger/OpenAPI 2 document; recorded as a scoped gap, not a failed scan."""


def swagger_gap(relative: str) -> CoverageIssue:
    return CoverageIssue(
        CoverageReason.UNSUPPORTED,
        relative,
        1,
        "Swagger/OpenAPI 2 document is not compared; only OpenAPI 3.x contracts are checked.",
    )


def _document(path: Path, root: Path) -> dict[str, Any]:
    data = (
        json.loads(path.read_text())
        if path.suffix.lower() == ".json"
        else yaml.load(path.read_text(), Loader=_OpenApiLoader)
    )
    relative = path.relative_to(root)
    if not isinstance(data, dict) or not isinstance(data.get("paths"), dict):
        raise ValueError(f"Invalid OpenAPI document: {relative}")
    if str(data.get("swagger", "")).startswith("2.") and "openapi" not in data:
        raise UnsupportedOpenApiVersion(f"Swagger/OpenAPI 2 document: {relative}")
    if not str(data.get("openapi", "")).startswith("3."):
        raise ValueError(f"Only OpenAPI 3.x compatibility is supported: {relative}")
    return data


def _mapped_contracts(root: Path, services: tuple[Service, ...]) -> dict[Path, str]:
    manifest = root / "maze-contracts.json"
    if not manifest.exists():
        return {}
    value = json.loads(manifest.read_text())
    if (
        not isinstance(value, dict)
        or value.get("schema_version") != 1
        or not isinstance(value.get("contracts"), dict)
    ):
        raise ValueError(
            "Invalid maze-contracts.json; expected schema_version 1 and contracts mapping"
        )
    names = {service.name for service in services}
    mapped: dict[Path, str] = {}
    for service, relative in value["contracts"].items():
        if not isinstance(service, str) or not service or (names and service not in names):
            raise ValueError("Contract mapping must name a discovered service")
        if (
            not isinstance(relative, str)
            or Path(relative).is_absolute()
            or ".." in Path(relative).parts
        ):
            raise ValueError("Contract mapping paths must be repository-relative")
        path = (root / relative).resolve()
        if (
            not path.is_relative_to(root)
            or not path.is_file()
            or path.suffix.lower() not in {".json", ".yaml", ".yml"}
        ):
            raise ValueError("Contract mapping must reference an existing contained JSON/YAML file")
        if path in mapped:
            raise ValueError("A contract file cannot be assigned to multiple services")
        mapped[path] = service
    return mapped


class OpenApiSpecRepository:
    def __init__(self, *, cache: ExtractionCache | None = None) -> None:
        self.cache = cache
        self.coverage: tuple[CoverageIssue, ...] = ()
        self.paths: dict[str, tuple[str, ...]] = {}

    def load(self, directory: TargetPath) -> dict[str, dict[str, Any]]:
        directory = Path(directory).resolve()
        cache = self.cache
        if cache is not None and directory in cache.specs:
            self.coverage = cache.spec_coverage.get(directory, ())
            self.paths = cache.spec_paths.get(directory, {})
            return cache.specs[directory]
        services = discover_services(directory, cache=cache)
        explicit = _mapped_contracts(directory, services)
        resolver = ServiceResolver(
            cache=cache,
            configs={
                service.name: read_config(directory / service.root, cache=cache)
                for service in services
            },
            aliases=service_aliases(directory, services, cache=cache),
            blocked_aliases=frozenset(
                s.name for s in read_compose(directory, cache=cache).services if s.root is None
            ),
        )
        specs: dict[str, dict[str, Any]] = {}
        paths: dict[str, tuple[str, ...]] = {}
        coverage: list[CoverageIssue] = []
        candidates = set(explicit)
        context = current_context(directory, cache=cache)
        external_files = (
            {
                directory / route.contract_file
                for route in context.routes
                if route.contract_file is not None
            }
            if context is not None and directory == context.target
            else set()
        )
        candidates.update(
            path
            for path in directory.rglob("*")
            if path.is_file() and (path.name.lower() in NAMES or _GENERATED.fullmatch(path.name))
        )
        for path in sorted(candidates):
            if path in external_files:
                if path in explicit:
                    raise ValueError("External route contract is also assigned to a local service")
                continue
            rel = path.relative_to(directory)
            if path not in explicit and any(part in _IGNORED for part in rel.parts):
                continue
            if not path.resolve().is_relative_to(directory):
                raise ValueError("Contract path escapes source directory")
            service = explicit.get(path)
            generated = _GENERATED.fullmatch(path.name)
            if service is None and generated:
                matches = resolver.candidates(generated[1])
                if len(matches) > 1:
                    raise ValueError(
                        f"Ambiguous generated contract service: {rel}; use maze-contracts.json"
                    )
                service = next(iter(matches)) if matches else None
            elif service is None:
                service = owner(rel.as_posix(), services)
                # Baseline-only directories retain their explicit directory identity.
                if service is None and not services and len(rel.parts) > 1:
                    service = rel.parts[0]
            try:
                data = _document(path, directory)
            except UnsupportedOpenApiVersion:
                coverage.append(swagger_gap(rel.as_posix()))
                continue
            if service is None:
                coverage.append(
                    CoverageIssue(
                        CoverageReason.MISSING_CONTRACT,
                        rel.as_posix(),
                        1,
                        "Existing contract has no unambiguous service owner; add maze-contracts.json.",
                    )
                )
                continue
            if service in specs and specs[service] != data:
                raise ValueError(
                    f"Multiple differing specifications for {service}; select one contract per service."
                )
            specs[service] = data
            paths[service] = (*paths.get(service, ()), rel.as_posix())
        for path in sorted(external_files):
            relative = path.relative_to(directory).as_posix()
            key = "external:" + relative
            try:
                specs[key] = _document(path, directory)
            except UnsupportedOpenApiVersion:
                coverage.append(swagger_gap(relative))
                continue
            paths[key] = (relative,)
        self.coverage = tuple(coverage)
        self.paths = paths
        if cache is not None:
            cache.specs[directory] = specs
            cache.spec_paths[directory] = paths
            cache.spec_coverage[directory] = self.coverage
        return specs
