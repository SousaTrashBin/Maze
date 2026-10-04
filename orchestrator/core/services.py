"""Conservative service-root discovery shared by topology and change planning."""

from dataclasses import dataclass
from pathlib import Path

from orchestrator.core.maven import projects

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


def discover_services(target: Path) -> tuple[Service, ...]:
    roots = {path.parent for path, project in projects(target) if project.packaging != "pom"}
    for marker in ("build.gradle", "build.gradle.kts", "pyproject.toml", "package.json"):
        roots.update(
            p.parent
            for p in target.rglob(marker)
            if not any(
                part in IGNORED or part.startswith(".") for part in p.relative_to(target).parts[:-1]
            )
        )
    if not roots and (target / "src").is_dir():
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
