"""Conservative service-root discovery shared by topology and change planning."""

import tomllib
from dataclasses import dataclass
from pathlib import Path

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.discovery.compose import read_compose
from orchestrator.core.discovery.maven import projects

IGNORED = frozenset(
    {
        ".git",
        ".github",
        ".venv",
        "node_modules",
        "target",
        "build",
        "tests",
        "test",
        "infra",
        "helm",
        "ci",
        "pipeline",
        "docs",
        "scripts",
        "deploy",
        "workloads",
        "__pycache__",
    }
)


@dataclass(frozen=True, slots=True)
class Service:
    name: str
    root: str


def discover_services(target: Path, *, cache: ExtractionCache | None = None) -> tuple[Service, ...]:
    from orchestrator.core.analysis.basis import AnalysisBasis
    from orchestrator.core.analysis.cache import current_cache
    from orchestrator.core.discovery.inventory import ModuleRole, project_inventory

    cache = current_cache(cache)
    target = target.resolve()
    modules = project_inventory(target, cache=cache).modules
    selected = current_cache(cache)
    source_basis = (
        selected is not None
        and selected.target == target
        and selected.analysis_basis is AnalysisBasis.SOURCE
    )
    libraries = {
        module.root
        for module in modules
        if module.role in {ModuleRole.LIBRARY, ModuleRole.AGGREGATOR}
    }
    if not source_basis:
        libraries.difference_update(
            s.root for s in read_compose(target, cache=cache).services if s.root is not None
        )
    if not source_basis and cache is not None and cache.deployment_context is not None:
        libraries.difference_update(s.root for s in cache.deployment_context.services)
    roots = {
        path.parent for path, project in projects(target, cache=cache) if project.packaging != "pom"
    }
    roots.update(target / module.root for module in modules)
    if not source_basis:
        roots.update(
            target / service.root
            for service in read_compose(target, cache=cache).services
            if service.root is not None
        )
    for marker in ("build.gradle", "build.gradle.kts", "package.json"):
        roots.update(
            p.parent
            for p in target.rglob(marker)
            if not any(
                part in IGNORED or part.startswith(".") for part in p.relative_to(target).parts[:-1]
            )
        )
    for marker in ("pyproject.toml", "requirements.txt", "Dockerfile"):
        for path in target.rglob(marker):
            if any(
                part in IGNORED or part.startswith(".")
                for part in path.relative_to(target).parts[:-1]
            ):
                continue
            directory = path.parent
            if marker == "pyproject.toml":
                metadata = tomllib.loads(path.read_text(encoding="utf-8"))
                packaging = isinstance(metadata.get("project"), dict) or isinstance(
                    metadata.get("tool", {}).get("poetry"), dict
                )
                if packaging:
                    roots.add(directory)
            elif marker == "requirements.txt" and (directory / "main.py").is_file():
                roots.add(directory)
            elif (
                marker == "Dockerfile"
                and not source_basis
                and ((directory / "src").is_dir() or any(directory.glob("*.py")))
            ):
                roots.add(directory)
    if not roots and (target / "src").is_dir() and not (target / "pyproject.toml").is_file():
        roots.add(target)
    selected_cache = current_cache(cache)
    selection = selected_cache.deployment_context if selected_cache is not None else None
    if (
        not source_basis
        and selection is not None
        and selection.target.resolve() == target
        and selection.compose_profiles is not None
    ):
        selected_roots = {s.root for s in selection.services} or {
            s.root for s in read_compose(target, cache=cache).services if s.root is not None
        }
        roots = {p for p in roots if p.relative_to(target).as_posix() in selected_roots}
    return tuple(
        Service(name=p.relative_to(target).as_posix(), root=p.relative_to(target).as_posix())
        for p in sorted(roots)
        if p.relative_to(target).as_posix() not in libraries
        if not any(part in IGNORED or part.startswith(".") for part in p.relative_to(target).parts)
    )


def owner(path: str, services: tuple[Service, ...]) -> str | None:
    relative = Path(path)
    matches = [
        service
        for service in services
        if service.root == "."
        or relative == Path(service.root)
        or Path(service.root) in relative.parents
    ]
    return max(matches, key=lambda service: len(Path(service.root).parts)).name if matches else None


def service_aliases(
    target: Path, services: tuple[Service, ...], *, cache: ExtractionCache | None = None
) -> dict[str, set[str]]:
    """Map Compose hostnames to known roots; ambiguity remains explicit."""
    roots = {service.root: service.name for service in services}
    aliases: dict[str, set[str]] = {}
    for service in read_compose(target, cache=cache).services:
        if service.root in roots:
            aliases.setdefault(service.name, set()).add(roots[service.root])
            for network in service.networks:
                for alias in network.aliases:
                    aliases.setdefault(alias, set()).add(roots[service.root])
    from orchestrator.core.analysis.cache import current_cache

    cache = current_cache(cache)
    if (
        cache is not None
        and cache.target.resolve() == target.resolve()
        and cache.deployment_context is not None
    ):
        for alias, root in cache.deployment_context.aliases:
            if root in roots:
                aliases.setdefault(alias, set()).add(roots[root])
    return aliases
