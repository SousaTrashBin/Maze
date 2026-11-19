"""Bounded captured declaration inventory; no script or remote include execution."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.configuration_destinations import configuration_destinations
from orchestrator.core.discovery.deployment import DeploymentContext
from orchestrator.core.discovery.deployment_relationships import (
    RelationshipKind,
    RelationshipStatus,
)
from orchestrator.core.discovery.gateway import configured_routes
from orchestrator.core.discovery.services import Service


class DeclarationKind(StrEnum):
    CI = "ci"
    GATEWAY = "gateway"


@dataclass(frozen=True, slots=True)
class DeclarationWitness:
    file: str
    line: int
    kind: str


@dataclass(frozen=True, slots=True)
class DeclarationFact:
    kind: DeclarationKind
    witnesses: tuple[DeclarationWitness, ...] = ()
    coverage: tuple[CoverageIssue, ...] = ()


def _mapping(node: Node | None) -> dict[str, Node]:
    if not isinstance(node, MappingNode):
        return {}
    keys = [k.value for k, _ in node.value if isinstance(k, ScalarNode)]
    if len(keys) != len(node.value) or len(keys) != len(set(keys)):
        raise ValueError("Unresolved declaration mapping")
    return {k.value: v for k, v in node.value if isinstance(k, ScalarNode)}


def _gap(file: str, detail: str) -> CoverageIssue:
    return CoverageIssue(CoverageReason.UNSUPPORTED, file, 1, detail)


def _mask(match: re.Match[str]) -> str:
    return re.sub(r"[^\n]", " ", match[0])


def _string(node: Node | None) -> bool:
    return (
        isinstance(node, ScalarNode)
        and node.tag == "tag:yaml.org,2002:str"
        and bool(node.value.strip())
    )


def _commands(node: Node | None) -> bool:
    return (
        _string(node)
        or isinstance(node, SequenceNode)
        and bool(node.value)
        and all(_string(n) for n in node.value)
    )


# Strings and comments in Java-like sources (Jenkinsfile, Java), masked before matching code.
_LITERALS_AND_COMMENTS = re.compile(
    r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|//[^\n]*|/\*.*?\*/""", re.S
)
# Hosted CI formats: (kind, command keys, keys that import configuration from elsewhere).
_HOSTED_CI = {
    ".travis.yml": ("travis", {"script", "install", "before_script"}, {"import"}),
    ".circleci/config.yml": ("circleci", {"run"}, {"orbs"}),
    # CircleCI 1.0 phases (machine/dependencies/test) run their override/pre/post commands.
    "circle.yml": ("circleci", {"override", "pre", "post"}, set()),
    "azure-pipelines.yml": (
        "azure-pipelines",
        {"script", "bash", "pwsh", "powershell", "task"},
        {"extends", "template"},
    ),
    "bitbucket-pipelines.yml": ("bitbucket-pipelines", {"script"}, {"import"}),
}


def _keyed(node: Node | None, keys: set[str]) -> list[tuple[ScalarNode, Node]]:
    """Every (key, value) pair named in keys, at any depth."""
    if isinstance(node, SequenceNode):
        return [pair for child in node.value for pair in _keyed(child, keys)]
    if not isinstance(node, MappingNode):
        return []
    found = []
    for key, value in node.value:
        if isinstance(key, ScalarNode) and key.value in keys:
            found.append((key, value))
        found.extend(_keyed(value, keys))
    return found


def _hosted_key(file: str) -> str | None:
    """Hosted CI format of a file at the root or in a subproject (e.g. ui/.travis.yml)."""
    return next((k for k in _HOSTED_CI if file == k or file.endswith("/" + k)), None)


def _hosted_ci(file: str, text: str) -> tuple[bool, bool, int]:
    """Return (known pipeline, externally composed, witness line) for a hosted CI file."""
    kind, commands, imports = _HOSTED_CI[_hosted_key(file) or file]
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    top = _mapping(root)
    keys = [
        key
        for key, value in _keyed(root, commands)
        if _commands(value) or _string(_mapping(value).get("command"))
    ]
    # Travis runs a default build for the declared language when no script is given.
    language = top.get("language") if kind == "travis" else None
    if _string(language):
        keys.insert(0, next(k for k, _ in root.value if k.value == "language"))
    line = keys[0].start_mark.line + 1 if keys else 1
    return bool(keys), bool(_keyed(root, imports)), line


def _ci(files: Mapping[str, str]) -> DeclarationFact:
    witnesses = []
    coverage = []
    for file, text in sorted(files.items()):
        path = PurePosixPath(file)
        github = path.parent == PurePosixPath(".github/workflows") and path.suffix in {
            ".yml",
            ".yaml",
        }
        if (hosted := _hosted_key(file)) is not None:
            try:
                known, external, line = _hosted_ci(file, text)
            except (yaml.YAMLError, ValueError):
                known, external, line = False, False, 1
            if known:
                witnesses.append(DeclarationWitness(file, line, _HOSTED_CI[hosted][0]))
            if not known or external:
                coverage.append(
                    _gap(
                        file,
                        "CI declaration is malformed, unsupported or externally composed; effective pipeline and hosted success are unknown.",
                    )
                )
            continue
        if not github and file not in {".gitlab-ci.yml", ".gitlab-ci.yaml", "Jenkinsfile"}:
            continue
        kind = "github-actions" if github else "jenkins" if file == "Jenkinsfile" else "gitlab-ci"
        known = False
        external = False
        uncertain = False
        line = 1
        try:
            if kind == "jenkins":
                code = _LITERALS_AND_COMMENTS.sub(_mask, text)
                match = re.search(r"\bpipeline\s*\{", code)
                known = bool(
                    match
                    and re.search(r"\bstages\s*\{", code)
                    and re.search(r"\bstage\s*\(", code)
                    and code.count("{") == code.count("}")
                )
                external = bool(re.search(r"\b(?:library|load|evaluate)\b|@Library", code))
                line = code.count("\n", 0, match.start()) + 1 if match else 1
            else:
                top = _mapping(yaml.compose(text, Loader=yaml.SafeLoader))
                jobs = _mapping(top.get("jobs")) if github else top
                external = not github and "include" in top
                for key, job in jobs.items():
                    if not github and (
                        key
                        in {
                            "stages",
                            "variables",
                            "default",
                            "workflow",
                            "include",
                            "image",
                            "services",
                            "before_script",
                            "after_script",
                        }
                        or key.startswith(".")
                    ):
                        continue
                    try:
                        fields = _mapping(job)
                    except ValueError:
                        uncertain = True
                        continue
                    job_known = False
                    external |= any(k in fields for k in ("uses", "trigger", "extends"))
                    steps = fields.get("steps")
                    if (
                        github
                        and isinstance(steps, SequenceNode)
                        and fields.get("runs-on")
                        and "on" in top
                    ):
                        for step in steps.value:
                            try:
                                values = _mapping(step)
                            except ValueError:
                                uncertain = True
                                continue
                            commands = [k for k in ("run", "uses") if k in values]
                            if len(commands) == 1 and _string(values[commands[0]]):
                                known = True
                                job_known = True
                                line = job.start_mark.line + 1
                            else:
                                uncertain = True
                    elif not github and _commands(fields.get("script")):
                        known = True
                        job_known = True
                        line = job.start_mark.line + 1
                    if not job_known:
                        uncertain = True
        except (yaml.YAMLError, ValueError):
            known = False
        if known:
            witnesses.append(DeclarationWitness(file, line, kind))
        if not known or external or uncertain:
            coverage.append(
                _gap(
                    file,
                    "CI declaration is malformed, unsupported or externally composed; effective pipeline and hosted success are unknown.",
                )
            )
    return DeclarationFact(DeclarationKind.CI, tuple(witnesses), tuple(coverage))


def declaration_facts(
    files: Mapping[str, str],
    services: tuple[Service, ...],
    configuration: Mapping[str, Mapping[str, str]],
    deployment: DeploymentContext | None,
) -> tuple[DeclarationFact, ...]:
    nginx = configuration_destinations(files, services)
    witnesses = [
        DeclarationWitness(d.file, d.line, "nginx-routing")
        for d in nginx.destinations
        if d.kind == "nginx-routing"
    ]
    coverage = [c for c in nginx.coverage if c.file.endswith(".conf")]
    if deployment:
        witnesses.extend(
            DeclarationWitness(r.file, 1, "selected-gateway-route")
            for r in deployment.relationships
            if r.kind is RelationshipKind.ROUTING and r.file in files
        )
        coverage.extend(
            _gap(
                r.file,
                "Selected gateway routing declaration remains unresolved; runtime routing is unknown.",
            )
            for r in deployment.relationships
            if r.kind is RelationshipKind.ROUTING and r.status is RelationshipStatus.UNRESOLVED
        )
    for root, config in configuration.items():
        if any(k.startswith("spring.cloud.gateway") for k in config):
            candidates = [
                f
                for f in files
                if PurePosixPath(f).is_relative_to(root)
                and PurePosixPath(f).name.startswith("application")
            ]
            file = sorted(candidates)[0] if len(candidates) == 1 else root
            routes = configured_routes(root, config, file)
            if routes and file in files:
                witnesses.append(DeclarationWitness(file, 1, "spring-gateway"))
            if not routes or any(r.limits for r in routes) or file not in files:
                coverage.append(
                    _gap(
                        file,
                        "Spring Gateway declaration or configuration origin is unresolved; deployment behavior is unknown.",
                    )
                )
    for file, text in sorted(files.items()):
        if PurePosixPath(file).suffix not in {".java", ".kt"}:
            continue
        # Spring Cloud Netflix Zuul: the annotation makes the application a routing proxy.
        if "EnableZuul" in text:
            code = _LITERALS_AND_COMMENTS.sub(_mask, text)
            if match := re.search(r"@(?:[\w.]+\.)?EnableZuul(?:Proxy|Server)\b", code):
                line = code.count("\n", 0, match.start()) + 1
                witnesses.append(DeclarationWitness(file, line, "zuul-gateway"))
        # Spring Cloud Gateway routes declared in Java: a @Bean returning a RouteLocator.
        if "RouteLocator" in text:
            code = _LITERALS_AND_COMMENTS.sub(_mask, text)
            if "org.springframework.cloud.gateway" in code and (
                match := re.search(
                    r"@(?:[\w.]+\.)?Bean\b[^;{}]*?\b(?:[\w.]+\.)?RouteLocator\s+\w+\s*\(", code
                )
            ):
                line = code.count("\n", 0, match.start()) + 1
                witnesses.append(DeclarationWitness(file, line, "spring-gateway-bean"))
                coverage.append(
                    _gap(
                        file,
                        "Spring Gateway RouteLocator bean declaration only; route predicates and destinations are not modeled.",
                    )
                )
    for file, text in sorted(files.items()):
        if PurePosixPath(file).suffix == ".conf" and re.search(r"(?m)^\s*include\s+", text):
            coverage.append(
                _gap(
                    file,
                    "Nginx includes are not expanded; external routing declarations may be unavailable.",
                )
            )
        if PurePosixPath(file).suffix not in {".yaml", ".yml"} or file.startswith(".github/"):
            continue
        try:
            resources: list[Node | None] = []
            for node in yaml.compose_all(text, Loader=yaml.SafeLoader):
                top = _mapping(node)
                kind = top.get("kind")
                if isinstance(kind, ScalarNode) and kind.value == "List":
                    items = top.get("items")
                    resources.extend(items.value if isinstance(items, SequenceNode) else [])
                else:
                    resources.append(node)
            for node in resources:
                top = _mapping(node)
                kind = top.get("kind")
                if not isinstance(kind, ScalarNode) or kind.value != "Ingress":
                    continue
                spec = _mapping(top.get("spec"))
                rules = spec.get("rules")
                if (
                    isinstance(rules, SequenceNode)
                    and rules.value
                    or isinstance(spec.get("defaultBackend"), MappingNode)
                ):
                    witnesses.append(
                        DeclarationWitness(file, kind.start_mark.line + 1, "kubernetes-ingress")
                    )
                coverage.append(
                    _gap(
                        file,
                        "Ingress declaration inventory only; controller, backend ownership and selected deployment remain bounded.",
                    )
                )
        except (yaml.YAMLError, ValueError):
            coverage.append(
                _gap(
                    file,
                    "YAML declaration inventory is unresolved; a gateway declaration may be unavailable.",
                )
            )
    return (
        _ci(files),
        DeclarationFact(
            DeclarationKind.GATEWAY,
            tuple(sorted(set(witnesses), key=lambda w: (w.file, w.line, w.kind))),
            tuple(dict.fromkeys(coverage)),
        ),
    )
