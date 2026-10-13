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
    target = target.resolve()
    roots = {
        path.parent for path, project in projects(target, cache=cache) if project.packaging != "pom"
    }
    roots.update(
        target / service.root
        for service in read_compose(target).services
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
            elif marker == "Dockerfile" and (
                (directory / "src").is_dir() or any(directory.glob("*.py"))
            ):
                roots.add(directory)
    if not roots and (target / "src").is_dir() and not (target / "pyproject.toml").is_file():
        roots.add(target)
    return tuple(
        Service(name=p.relative_to(target).as_posix(), root=p.relative_to(target).as_posix())
        for p in sorted(roots)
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


def service_aliases(target: Path, services: tuple[Service, ...]) -> dict[str, set[str]]:
    """Map Compose hostnames to known roots; ambiguity remains explicit."""
    roots = {service.root: service.name for service in services}
    aliases: dict[str, set[str]] = {}
    for service in read_compose(target).services:
        if service.root in roots:
            aliases.setdefault(service.name, set()).add(roots[service.root])
    return aliases
