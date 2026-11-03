"""Bounded build-module roles; unknown modules remain service candidates."""

import re
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from pathlib import Path

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.discovery.compose import read_compose
from orchestrator.core.discovery.maven import projects


class ModuleRole(StrEnum):
    APPLICATION = "application"
    LIBRARY = "library"
    AGGREGATOR = "aggregator"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class BuildModule:
    root: str
    build_system: str
    role: ModuleRole
    framework: str | None = None
    framework_version: str | None = None
    source_roots: tuple[str, ...] = ()
    project_dependencies: tuple[str, ...] = ()
    diagnostics: tuple[str, ...] = ()
    consuming_applications: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        value = asdict(self)
        return {key: list(item) if isinstance(item, tuple) else item for key, item in value.items()}


@dataclass(frozen=True, slots=True)
class ProjectInventory:
    modules: tuple[BuildModule, ...]


def _code(text: str, *, strings: bool = False) -> str:
    """Discard comments and optionally Java literals before heuristic discovery."""
    pattern = r'"""[\s\S]*?"""|"(?:\\.|[^"\\])*"|\x27(?:\\.|[^\x27\\])*\x27|//[^\n]*|/\*[\s\S]*?\*/'
    return re.sub(
        pattern,
        lambda match: match[0] if strings and match[0].startswith(('"', "'")) else " ",
        text,
    )


def project_inventory(target: Path, *, cache: ExtractionCache | None = None) -> ProjectInventory:
    target = target.resolve()
    if not target.is_dir():
        raise ValueError("Source directory does not exist")
    if cache is None:
        return _project_inventory(target)
    if target not in cache.inventories:
        cache.inventories[target] = _project_inventory(target, cache=cache)
    return cache.inventories[target]


def _project_inventory(target: Path, *, cache: ExtractionCache | None = None) -> ProjectInventory:
    from orchestrator.core.discovery.services import IGNORED

    maven = tuple(projects(target, cache=cache))
    coordinates: dict[tuple[str, str], list[str]] = {}
    for path, project in maven:
        coordinates.setdefault(project.coordinates, []).append(
            path.parent.relative_to(target).as_posix()
        )
    modules = []
    quarkus_launchers: set[str] = set()
    for path, project in maven:
        relative = path.parent.relative_to(target).as_posix()
        if any(plugin.artifact_id == "quarkus-maven-plugin" for plugin in project.plugins):
            quarkus_launchers.add(relative)
        dependencies = tuple(
            sorted(
                {
                    matches[0]
                    for dependency in project.dependencies
                    if len(matches := coordinates.get(dependency.coordinates, [])) == 1
                    and matches[0] != relative
                }
            )
        )
        groups = {
            dependency.group_id
            for dependency in (*project.dependencies, *project.managed_dependencies)
        }
        groups.add(project.properties.get("project.parent.groupId", ""))
        framework = (
            "quarkus"
            if any(g.startswith("io.quarkus") for g in groups)
            else ("spring" if any(g.startswith("org.springframework") for g in groups) else None)
        )
        version = project.properties.get(
            "quarkus.platform.version" if framework == "quarkus" else "spring-boot.version"
        )
        if (
            not version
            and project.properties.get("project.parent.artifactId") == "spring-boot-starter-parent"
        ):
            version = project.properties.get("project.parent.version")
        modules.append(
            BuildModule(
                relative,
                "maven",
                ModuleRole.AGGREGATOR if project.packaging == "pom" else ModuleRole.UNKNOWN,
                framework,
                version,
                project_dependencies=dependencies,
            )
        )
    existing = {module.root for module in modules}
    for marker in ("build.gradle", "build.gradle.kts"):
        for path in sorted(target.rglob(marker)):
            gradle_root = path.parent.relative_to(target)
            if gradle_root.as_posix() in existing or any(
                p in IGNORED or p.startswith(".") for p in gradle_root.parts
            ):
                continue
            if path.is_symlink() or not path.resolve().is_relative_to(target):
                raise ValueError("Build module contains symbolic links")
            text = _code(path.read_text(), strings=True)
            plugin = re.search(
                r"""(?:id\s*\(?\s*["'])(org\.springframework\.boot|io\.quarkus)["']\s*\)?(?:\s+version\s+["']([^"']+)["'])?""",
                text,
            )
            dependency = re.search(
                r"""\b(?:implementation|api|compileOnly|runtimeOnly)\s*\(?\s*["'](io\.quarkus|org\.springframework\.boot):[^:"']+:([^"']+)["']""",
                text,
            )
            declared_framework = (
                ("spring" if plugin[1].startswith("org.springframework") else "quarkus")
                if plugin
                else ("spring" if dependency[1] == "org.springframework.boot" else "quarkus")
                if dependency
                else None
            )
            modules.append(
                BuildModule(
                    gradle_root.as_posix(),
                    "gradle",
                    ModuleRole.UNKNOWN,
                    declared_framework,
                    plugin[2] if plugin else dependency[2] if dependency else None,
                    diagnostics=(
                        "Gradle effective project dependencies and source sets require isolated build preparation.",
                    ),
                )
            )
            existing.add(gradle_root.as_posix())
            if plugin and plugin[1] == "io.quarkus":
                quarkus_launchers.add(gradle_root.as_posix())
    gradle_children: dict[str, set[str]] = {}
    for marker in ("settings.gradle", "settings.gradle.kts"):
        for path in sorted(target.rglob(marker)):
            if any(p in IGNORED or p.startswith(".") for p in path.relative_to(target).parts[:-1]):
                continue
            if path.is_symlink() or not path.resolve().is_relative_to(target):
                raise ValueError("Gradle settings contain symbolic links")
            settings_root = path.parent.relative_to(target).as_posix()
            included = set()
            literal = True
            for match in re.finditer(
                r"\binclude\s*(?:\(([^)]*)\)|([^\r\n;]+))", _code(path.read_text(), strings=True)
            ):
                arguments = match[1] if match[1] is not None else match[2]
                if re.sub(r"""["'][^"']+["']|[\s,]""", "", arguments):
                    literal = False
                    continue
                for name in re.findall(r"""["'](:?[A-Za-z0-9_:-]+)["']""", arguments):
                    directory = path.parent / name.lstrip(":").replace(":", "/")
                    if not directory.is_dir() or directory.is_symlink():
                        literal = False
                        continue
                    relative_root = directory.relative_to(target).as_posix()
                    included.add(relative_root)
                    if relative_root not in existing:
                        modules.append(BuildModule(relative_root, "gradle", ModuleRole.UNKNOWN))
                        existing.add(relative_root)
            if literal and included:
                gradle_children[settings_root] = included
    gradle_modules = {module.root for module in modules if module.build_system == "gradle"}
    for index, module in enumerate(modules):
        if module.build_system != "gradle":
            continue
        directory = target / module.root
        settings_directory = directory
        while settings_directory != target and not any(
            (settings_directory / n).is_file() for n in ("settings.gradle", "settings.gradle.kts")
        ):
            settings_directory = settings_directory.parent
        gradle_dependencies: set[str] = set()
        for marker in ("build.gradle", "build.gradle.kts"):
            path = directory / marker
            if path.is_file():
                for name in re.findall(
                    r"""\bproject\s*\(\s*(?:path\s*[:=]\s*)?["'](:[A-Za-z0-9_:-]+)["']""",
                    _code(path.read_text(), strings=True),
                ):
                    relative_root = (
                        (settings_directory / name.lstrip(":").replace(":", "/"))
                        .relative_to(target)
                        .as_posix()
                    )
                    if relative_root in gradle_modules and relative_root != module.root:
                        gradle_dependencies.add(relative_root)
        aggregate = module.root in gradle_children and not (directory / "src").exists()
        modules[index] = replace(
            module,
            project_dependencies=tuple(sorted(gradle_dependencies)),
            role=ModuleRole.AGGREGATOR if aggregate else module.role,
        )
    referenced = {dependency for module in modules for dependency in module.project_dependencies}
    from orchestrator.core.analysis.basis import AnalysisBasis
    from orchestrator.core.analysis.cache import current_cache

    active = current_cache(cache)
    source_basis = (
        active is not None
        and active.target == target
        and active.analysis_basis is AnalysisBasis.SOURCE
    )
    deployed = (
        set()
        if source_basis
        else {service.root for service in read_compose(target, cache=cache).services}
    )
    result = []
    for module in modules:
        directory = target / module.root
        source_directories = tuple(
            directory / name for name in ("src/main/java", "src/main/kotlin", "src/main/proto")
        )
        roots = tuple(
            path.relative_to(target).as_posix() for path in source_directories if path.is_dir()
        )
        role = module.role
        framework = module.framework
        production_source = any(
            (directory / name).is_dir()
            for name in ("src/main/java", "src/main/kotlin", "src/main/proto")
        )
        application = False
        endpoints = False
        uncertain = False
        if roots:
            for file in sorted(
                path
                for source in source_directories
                for path in source.rglob("*")
                if path.suffix in {".java", ".kt"}
            ):
                if file.is_symlink() or not file.resolve().is_relative_to(target):
                    raise ValueError("Source contains symbolic links")
                text = _code(file.read_text())
                spring = bool(re.search(r"@(?:[\w.]+\.)?SpringBootApplication\b", text))
                quarkus = bool(re.search(r"@(?:[\w.]+\.)?QuarkusMain\b", text))
                endpoint = bool(
                    re.search(r"@(?:[\w.]+\.)?(?:RestController|Controller|Path)\b", text)
                )
                application |= spring or quarkus
                endpoints |= endpoint
                uncertain |= bool(re.search(r"\bmain\s*\(|@", text))
                spring_endpoint = endpoint and bool(
                    re.search(
                        r"\bimport\s+org\.springframework\.(?:web\.bind\.annotation|stereotype)\.(?:RestController|Controller|\*)\s*;"
                        r"|@org\.springframework\.web\.bind\.annotation\.RestController\b",
                        text,
                    )
                )
                if framework is None and (spring or spring_endpoint):
                    framework = "spring"
                if framework is None and quarkus:
                    framework = "quarkus"
        if role is not ModuleRole.AGGREGATOR:
            if (
                application
                or (endpoints and framework is not None and module.root not in referenced)
                or module.root in deployed
                or module.root in quarkus_launchers
                and module.root not in referenced
                and production_source
            ):
                role = ModuleRole.APPLICATION
            elif module.root in referenced and roots and (framework is not None or not uncertain):
                role = ModuleRole.LIBRARY
        diagnostics = module.diagnostics
        if role is ModuleRole.UNKNOWN:
            diagnostics += (
                "Deployment ownership is unknown; retained as a service candidate. Supply deployment evidence to disambiguate.",
            )
        if framework and role is not ModuleRole.AGGREGATOR:
            diagnostics += (
                "Effective dependencies are not resolved by read-only discovery; use isolated preparation or --java-dependencies.",
            )
        result.append(
            BuildModule(
                module.root,
                module.build_system,
                role,
                framework,
                module.framework_version,
                roots,
                module.project_dependencies,
                diagnostics,
            )
        )
    consumers: dict[str, set[str]] = {}
    dependency_graph = {module.root: module.project_dependencies for module in result}
    for app_module in result:
        if app_module.role is not ModuleRole.APPLICATION:
            continue
        pending = [app_module.root]
        seen: set[str] = set()
        while pending:
            name = pending.pop()
            if name in seen:
                continue
            seen.add(name)
            consumers.setdefault(name, set()).add(app_module.root)
            pending.extend(dependency_graph.get(name, ()))
    return ProjectInventory(
        tuple(
            replace(module, consuming_applications=tuple(sorted(consumers.get(module.root, ()))))
            for module in sorted(result, key=lambda module: module.root)
        )
    )
