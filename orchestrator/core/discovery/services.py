"""Conservative service-root discovery shared by topology and change planning."""

import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.capture import layout_parts
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.compose import read_compose
from orchestrator.core.discovery.dockerfile import read_dockerfile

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


def ignored(parts: Sequence[str], *, hidden: bool = True) -> bool:
    """Skip layout folders like build/ or tests/, never same-named packages inside a source set."""
    return any(part in IGNORED for part in layout_parts(parts)) or (
        hidden and any(part.startswith(".") for part in parts)
    )


@dataclass(frozen=True, slots=True)
class Service:
    name: str
    root: str


def discover_services(target: Path, *, cache: ExtractionCache | None = None) -> tuple[Service, ...]:
    from orchestrator.core.discovery.inventory import ModuleRole, project_inventory
    from orchestrator.core.discovery.maven import projects, reactor_roots

    target = target.resolve()
    modules = project_inventory(target, cache=cache).modules
    same_root = cache is not None and cache.target == target
    libraries = {
        module.root
        for module in modules
        if module.role in {ModuleRole.LIBRARY, ModuleRole.AGGREGATOR}
    }
    if not same_root:
        libraries.difference_update(
            s.root for s in read_compose(target, cache=cache).services if s.root is not None
        )
    if not same_root and cache is not None and cache.deployment_context is not None:
        libraries.difference_update(s.root for s in cache.deployment_context.services)
    roots = {target / module.root for module in modules}
    if not same_root:
        roots.update(
            target / service.root
            for service in read_compose(target, cache=cache).services
            if service.root is not None
        )
    for marker in ("build.gradle", "build.gradle.kts", "package.json"):
        roots.update(
            p.parent for p in target.rglob(marker) if not ignored(p.relative_to(target).parts[:-1])
        )
    for marker in ("pyproject.toml", "requirements.txt", "Dockerfile"):
        for path in target.rglob(marker):
            if ignored(path.relative_to(target).parts[:-1]):
                continue
            directory = path.parent
            if marker == "pyproject.toml":
                try:
                    metadata = tomllib.loads(path.read_text(encoding="utf-8"))
                    project = metadata.get("project", {})
                    tool = metadata.get("tool", {})
                    if (
                        not isinstance(project, dict)
                        or not isinstance(tool, dict)
                        or not isinstance(tool.get("poetry", {}), dict)
                    ):
                        raise ValueError("Invalid Python project table")
                except ValueError:
                    if cache is not None and same_root:
                        file = path.relative_to(target).as_posix()
                        cache.discovery_coverage[file] = CoverageIssue(
                            CoverageReason.UNSUPPORTED, file, 1, "Invalid Python project metadata."
                        )
                    continue
                if "project" in metadata or "poetry" in tool:
                    roots.add(directory)
            elif marker == "requirements.txt" and any(
                (directory / entry).is_file() for entry in ("main.py", "app.py", "server.py")
            ):
                roots.add(directory)
            elif marker == "Dockerfile":
                source_backed = (
                    (directory / "src").is_dir()
                    or any(directory.glob("*.py"))
                    or any(directory.glob("*.go"))
                )
                recipe = read_dockerfile(target, path)
                if "dockerfile_no_from" in recipe.limits and cache is not None and same_root:
                    file = path.relative_to(target).as_posix()
                    cache.discovery_coverage[file] = CoverageIssue(
                        CoverageReason.UNSUPPORTED, file, 1, "Dockerfile has no FROM declaration."
                    )
                configuration_backed = any(
                    copy.source.endswith(".conf") and (target / copy.source).is_file()
                    for copy in recipe.copies
                )
                if source_backed or configuration_backed:
                    roots.add(directory)
    if not roots and (target / "src").is_dir() and not (target / "pyproject.toml").is_file():
        roots.add(target)
    selection = cache.deployment_context if cache is not None else None
    if (
        not same_root
        and selection is not None
        and selection.target.resolve() == target
        and selection.compose_profiles is not None
    ):
        selected_roots = {s.root for s in selection.services} or {
            s.root for s in read_compose(target, cache=cache).services if s.root is not None
        }
        roots = {p for p in roots if p.relative_to(target).as_posix() in selected_roots}
    # A module outside the root reactor needs a deployment declaration to count here.
    reactor = reactor_roots(target, cache=cache)
    outside: set[str] = set()
    if reactor is not None:
        deployed = {s.root for s in read_compose(target, cache=cache).services if s.root}
        if cache is not None and cache.deployment_context is not None:
            deployed.update(s.root for s in cache.deployment_context.services)
        # Standalone modules packaged as runnable applications or images are still services.
        runnable = ("spring-boot-maven-plugin", "quarkus-maven-plugin", "docker", "jib")
        packaged = {
            path.parent.relative_to(target).as_posix()
            for path, project in projects(target, cache=cache)
            if any(marker in p.artifact_id for p in project.plugins for marker in runnable)
            or any(path.parent.glob("Dockerfile*"))
        }
        outside = {
            module.root
            for module in modules
            if module.build_system == "maven"
            and module.root not in reactor
            and module.root not in deployed | packaged
        }
    return tuple(
        Service(name=p.relative_to(target).as_posix(), root=p.relative_to(target).as_posix())
        for p in sorted(roots)
        if p.relative_to(target).as_posix() not in libraries | outside
        if not ignored(p.relative_to(target).parts)
    )


def owner(path: str, services: tuple[Service, ...]) -> str | None:
    relative = Path(path)
    ancestors = {relative, *relative.parents}
    matches = [
        service for service in services if service.root == "." or Path(service.root) in ancestors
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

    if (
        cache is not None
        and cache.target.resolve() == target.resolve()
        and cache.deployment_context is not None
    ):
        for alias, root in cache.deployment_context.aliases:
            if root in roots:
                aliases.setdefault(alias, set()).add(roots[root])
    return aliases
