"""Selected deployment traces; routing never creates application-call edges."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.discovery.config import environment_spellings
from orchestrator.core.discovery.configuration_destinations import configuration_destinations
from orchestrator.core.discovery.deployment import DeploymentContext, GatewayRoute
from orchestrator.core.discovery.deployment_selection import DeploymentKind, deployment_selections
from orchestrator.core.discovery.dockerfile import DockerfileFacts, read_dockerfile
from orchestrator.core.discovery.image_recipes import image_key, image_recipes
from orchestrator.core.discovery.kubernetes import KubernetesInventory, read_kubernetes
from orchestrator.core.discovery.services import Service
from orchestrator.core.presentation import SourceExcerpt
from orchestrator.core.source import source_excerpt
from orchestrator.core.yaml_input import BoundedYamlLoader


@dataclass(frozen=True, slots=True)
class RouteHop:
    kind: str
    identity: str
    sources: tuple[SourceExcerpt, ...]


@dataclass(frozen=True, slots=True)
class RoutingSite:
    file: str
    line: int
    destination: str
    path: str | None
    method: str | None
    path_partial: bool
    limits: tuple[str, ...] = ()
    namespace: str | None = None
    service_port: int | str | None = None
    kind: str = "nginx"


@dataclass(frozen=True, slots=True)
class RouteTrace:
    file: str
    line: int
    provider: str | None
    path: str | None
    method: str | None
    path_partial: bool
    target_port: int | None
    listener_port: int | None
    hops: tuple[RouteHop, ...]
    limits: tuple[str, ...]


def nginx_locations(files: Mapping[str, str]) -> tuple[RoutingSite, ...]:
    """Literal locations/proxy URIs only; no regex or rewrite evaluation."""
    result = []
    for file, text in sorted(files.items()):
        if not file.endswith(".conf"):
            continue
        stack: list[tuple[tuple[str, ...], int, list[tuple[tuple[str, ...], int]]]] = []
        statement: list[str] = []
        start = 0
        tokens = re.finditer(
            r'#[^\n]*|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|[^\s;{}#"\']+|[;{}]', text
        )
        for token in tokens:
            word = token[0]
            if word.startswith("#"):
                continue
            if word not in {";", "{", "}"}:
                if not statement:
                    start = token.start()
                statement.append(word.strip("\"'"))
                continue
            if word == "{":
                stack.append((tuple(statement), start, []))
            elif word == ";" and stack:
                stack[-1][2].append((tuple(statement), start))
            elif word == "}" and stack:
                header, offset, directives = stack.pop()
                if header and header[0] == "location":
                    proxies = [
                        (values, position)
                        for values, position in directives
                        if values and values[0] == "proxy_pass"
                    ]
                    for values, position in proxies:
                        limits = []
                        if re.search(r"\b(?:rewrite|try_files|error_page|return|include)\b", text):
                            limits.append("nginx_transformation_unsupported")
                        exact = len(header) == 3 and header[1] == "="
                        location = header[-1]
                        if not (len(header) == 2 or exact) or not re.fullmatch(
                            r"/[A-Za-z0-9._~/-]*", location
                        ):
                            limits.append("nginx_location_unsupported")
                        if len(proxies) != 1 or any(
                            d and d[0] in {"rewrite", "try_files", "return", "error_page", "if"}
                            for d, _ in directives
                        ):
                            limits.append("nginx_transformation_unsupported")
                        destination = values[1] if len(values) == 2 else ""
                        try:
                            parsed = urlsplit(destination)
                        except ValueError:
                            parsed = urlsplit("")
                            limits.append("nginx_destination_unsupported")
                        if (
                            parsed.scheme != "http"
                            or not parsed.hostname
                            or any(c in destination for c in "$%{}\\")
                            or parsed.query
                            or parsed.fragment
                        ):
                            limits.append("nginx_destination_unsupported")
                        if "//" in (parsed.path or location) or any(
                            p in {".", ".."} for p in (parsed.path or location).split("/")
                        ):
                            limits.append("nginx_path_normalization_unsupported")
                        methods = [
                            d[1] for d, _ in directives if len(d) == 2 and d[0] == "proxy_method"
                        ]
                        method = (
                            methods[0]
                            if len(methods) == 1
                            and methods[0]
                            in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
                            else None
                        )
                        if methods and method is None:
                            limits.append("nginx_method_unsupported")
                        result.append(
                            RoutingSite(
                                file,
                                text.count("\n", 0, position) + 1,
                                destination,
                                parsed.path or location,
                                method,
                                not exact,
                                tuple(limits),
                            )
                        )
                elif any(d and d[0] == "proxy_pass" for d, _ in directives):
                    for values, position in directives:
                        if values and values[0] == "proxy_pass":
                            result.append(
                                RoutingSite(
                                    file,
                                    text.count("\n", 0, position) + 1,
                                    values[1] if len(values) == 2 else "",
                                    None,
                                    None,
                                    True,
                                    ("nginx_location_unsupported",),
                                )
                            )
            statement = []
    return tuple(result)


def _witness(
    files: Mapping[str, str], file: str, key: str, label: str
) -> tuple[SourceExcerpt, ...]:
    text = files.get(file, "")
    if file.endswith(".properties"):
        return tuple(
            SourceExcerpt(file, number, match[0], label)
            for number, line in enumerate(text.splitlines(), 1)
            if (
                match := re.match(
                    r"\s*" + re.escape(key) + r"\s*[=:]\s*[0-9]+(?=\s*(?:[#!]|$))", line
                )
            )
        )
    if not file.endswith((".yaml", ".yml")):
        return ()
    snippets: list[SourceExcerpt] = []

    def visit(node: Node, prefix: str = "") -> None:
        if isinstance(node, MappingNode):
            for name, value in node.value:
                if not isinstance(name, ScalarNode):
                    continue
                path = (prefix + "." if prefix else "") + name.value
                if path == key and isinstance(value, ScalarNode):
                    snippets.extend(
                        (
                            SourceExcerpt(
                                file,
                                name.start_mark.line + 1,
                                text[name.start_mark.index : name.end_mark.index],
                                label,
                            ),
                            SourceExcerpt(
                                file,
                                value.start_mark.line + 1,
                                text[value.start_mark.index : value.end_mark.index],
                                label,
                            ),
                        )
                    )
                else:
                    visit(value, path)

    for document in yaml.compose_all(text, Loader=BoundedYamlLoader):
        if document is not None:
            visit(document)
    return tuple(snippets)


def effective_nginx_copy(facts: DockerfileFacts, source: str) -> bool:
    """Only an unambiguous effective final-stage config copy can prove selection."""
    if (
        facts.configuration_limits
        or facts.artifact_limits
        or any(copy.directory for copy in facts.copies)
    ):
        return False
    effective = {copy.destination: copy.source for copy in facts.copies}
    return any(
        copied == source
        and (destination == "/etc/nginx/nginx.conf" or "/etc/nginx/nginx.conf" not in effective)
        and (
            destination == "/etc/nginx/nginx.conf"
            or re.fullmatch(r"/etc/nginx/conf\.d/[^/]+\.conf", destination)
        )
        for destination, copied in effective.items()
    )


def _resource_witnesses(
    files: Mapping[str, str],
    file: str,
    kind: str,
    name: str,
    namespace: str,
    label: str,
    *,
    environment: tuple[str, ...] = (),
    container: str | None = None,
) -> tuple[SourceExcerpt, ...]:
    def mapping(node: Node) -> dict[str, Node]:
        return (
            {k.value: v for k, v in node.value if isinstance(k, ScalarNode)}
            if isinstance(node, MappingNode)
            else {}
        )

    def scalar(node: Node | None, default: str = "") -> str:
        return node.value if isinstance(node, ScalarNode) else default

    snippets: set[tuple[int, int, str]] = set()
    text = files.get(file, "")

    def visit(document: Node) -> None:
        row = mapping(document)
        if scalar(row.get("kind")) == "List":
            items = row.get("items")
            for item in items.value if isinstance(items, SequenceNode) else ():
                visit(item)
            return
        metadata = row.get("metadata")
        identity = mapping(metadata) if metadata is not None else {}
        if (
            scalar(row.get("kind")) != kind
            or scalar(identity.get("name")) != name
            or scalar(identity.get("namespace"), "default") != namespace
        ):
            return

        def emit(key: Node, value: Node) -> None:
            snippets.add(
                (
                    key.start_mark.line + 1,
                    key.start_mark.index,
                    text[key.start_mark.index : value.end_mark.index],
                )
            )

        def collect(node: Node) -> None:
            if isinstance(node, MappingNode):
                values = mapping(node)
                if environment and scalar(values.get("name")) == container:
                    entries = values.get("env")
                    for entry in entries.value if isinstance(entries, SequenceNode) else ():
                        setting = mapping(entry)
                        if scalar(setting.get("name")) in environment and isinstance(
                            setting.get("value"), ScalarNode
                        ):
                            for key, value in entry.value:
                                if scalar(key) in {"name", "value"}:
                                    emit(key, value)
                    return
                for key, value in node.value:
                    if not environment and scalar(key) in {
                        "name",
                        "namespace",
                        "image",
                        "port",
                        "targetPort",
                        "containerPort",
                        "selector",
                    }:
                        snippets.add(
                            (
                                key.start_mark.line + 1,
                                key.start_mark.index,
                                text[key.start_mark.index : value.end_mark.index],
                            )
                        )
                    # Environment/configuration values are deliberately excluded.
                    if scalar(key) not in {"env", "envFrom", "data", "stringData"}:
                        collect(value)
            elif isinstance(node, SequenceNode):
                for value in node.value:
                    collect(value)

        collect(document)

    for document in yaml.compose_all(files.get(file, ""), Loader=BoundedYamlLoader):
        if document is not None:
            visit(document)
    return tuple(
        SourceExcerpt(file, line, content, label)
        for line, _, content in sorted(snippets)
        if content
    )


def bind_route(
    site: RoutingSite,
    inventory: KubernetesInventory,
    context: DeploymentContext,
    services: tuple[Service, ...],
    configuration: Mapping[str, Mapping[str, str]],
    files: Mapping[str, str],
) -> RouteTrace:
    limits = list(site.limits)
    hops = [
        RouteHop(
            site.kind,
            f"{site.file}:{site.line}",
            source_excerpt(files, site.file, site.line, site.kind),
        )
    ]
    provider = None
    target_port = listener_port = None
    try:
        parsed = urlsplit(site.destination)
        port = site.service_port if site.service_port is not None else parsed.port or 80
    except ValueError:
        parsed = urlsplit("http://unknown")
        port = None
        limits.append("service_port_unresolved")
    matches = [
        s
        for s in inventory.services
        if (site.namespace is None or s.namespace == site.namespace)
        and (parsed.hostname == s.name or parsed.hostname in s.aliases)
    ]
    if len(matches) != 1:
        limits.append("service_ambiguous" if matches else "service_unresolved")
    else:
        service = matches[0]
        limits.extend(service.limits)
        hops.append(
            RouteHop(
                "service",
                f"{service.namespace}/{service.name}:{port}",
                _resource_witnesses(
                    files,
                    service.file,
                    "Service",
                    service.name,
                    service.namespace,
                    "Kubernetes Service",
                ),
            )
        )
        bindings = [
            p
            for p in service.ports
            if (p.name == port if isinstance(port, str) else p.port == port)
        ]
        if len(bindings) != 1:
            limits.append("service_port_unresolved")
        else:
            binding = bindings[0]
            limits.extend(binding.limits)
            if binding.protocol != "TCP":
                limits.append("service_protocol_unsupported")
            targets = {(t.workload_id, t.port, t.application) for t in binding.targets}
            applications = {t[2] for t in targets}
            target_ports = {t[1] for t in targets}
            if len(applications) != 1 or None in applications or len(target_ports) != 1:
                limits.append("ownership_unresolved")
            else:
                application = next(iter(applications))
                owners = [s for s in services if s.root == application]
                selected = [s for s in context.services if s.root == application]
                workloads = [w for w in inventory.workloads if w.id in {t[0] for t in targets}]
                if (
                    len(owners) != 1
                    or len(selected) != 1
                    or len(workloads) != len(targets)
                    or any(
                        w.application != application or not w.ownership_origin for w in workloads
                    )
                ):
                    limits.append("ownership_unresolved")
                else:
                    provider = owners[0].name
                    selection = selected[0]
                    target_port = next(iter(target_ports))
                    for workload in workloads:
                        limits.extend(workload.limits)
                        hops.append(
                            RouteHop(
                                "workload",
                                workload.id,
                                _resource_witnesses(
                                    files,
                                    workload.file,
                                    workload.kind,
                                    workload.name,
                                    workload.namespace,
                                    "owned workload",
                                ),
                            )
                        )
                    key = (
                        "server.port"
                        if selection.framework == "spring"
                        else "quarkus.http.port"
                        if selection.framework == "quarkus"
                        else ""
                    )
                    config = configuration.get(application or "", {})
                    if any(
                        key in config
                        for key in ("management.server.port", "quarkus.management.port")
                    ):
                        limits.append("additional_listener_unresolved")
                    names = environment_spellings(key, selection.framework) if key else ()
                    environment = dict(selection.environment)
                    provided = {environment[n] for n in names if environment.get(n) is not None}
                    value = next(iter(provided)) if len(provided) == 1 else config.get(key)
                    if len(provided) > 1:
                        value = None
                    if (
                        not key
                        or not names
                        or any(n not in environment for n in names)
                        or "maze.unknown-configuration-source" in config
                        or not value
                        or not re.fullmatch(r"[0-9]{1,5}", value)
                        or not 1 <= int(value) <= 65535
                    ):
                        limits.append("listener_unresolved")
                    else:
                        listener_port = int(value)
                        witnesses = tuple(
                            s
                            for file in selection.config_files
                            for s in _witness(files, file, key, "effective listener")
                        )
                        if any(environment.get(n) is not None for n in names) or not witnesses:
                            witnesses = tuple(
                                s
                                for w in workloads
                                for s in _resource_witnesses(
                                    files,
                                    w.file,
                                    w.kind,
                                    w.name,
                                    w.namespace,
                                    "effective listener override",
                                    environment=tuple(sorted(names)),
                                    container=w.container,
                                )
                            )
                        hops.append(RouteHop("listener", f"{provider}:{listener_port}", witnesses))
                        if not witnesses:
                            limits.append("listener_witness_unresolved")
    return RouteTrace(
        site.file,
        site.line,
        provider,
        site.path,
        site.method,
        site.path_partial,
        target_port,
        listener_port,
        tuple(hops),
        tuple(sorted(set(limits))),
    )


def extract_routing(
    target: Path,
    files: Mapping[str, str],
    services: tuple[Service, ...],
    configuration: Mapping[str, Mapping[str, str]],
    *,
    cache: ExtractionCache,
) -> tuple[RouteTrace, ...]:
    context = cache.deployment_context
    connected = {
        (d.file, d.line)
        for d in configuration_destinations(files, services).destinations
        if d.kind == "nginx-routing"
    }
    sites = [s for s in nginx_locations(files) if (s.file, s.line) in connected]

    def unresolved(reason: str) -> tuple[RouteTrace, ...]:
        return tuple(
            RouteTrace(
                s.file,
                s.line,
                None,
                s.path,
                s.method,
                s.path_partial,
                None,
                None,
                (
                    RouteHop(
                        "nginx",
                        f"{s.file}:{s.line}",
                        source_excerpt(files, s.file, s.line, "nginx"),
                    ),
                ),
                (*s.limits, reason),
            )
            for s in sites
        )

    if context is None:
        return unresolved("deployment_selection_unresolved")
    selected_inputs = {(i.path, i.sha256) for i in context.inputs}
    scenarios = [
        s
        for s in deployment_selections(target)
        if s.kind is DeploymentKind.KUBERNETES
        and {(i.path, i.sha256) for i in s.inputs} <= selected_inputs
    ]
    if len(scenarios) != 1:
        return unresolved("kubernetes_selection_unresolved")
    inventory = read_kubernetes(target, scenarios=tuple(scenarios))
    selected_sites = []
    image_sources = image_recipes(target) if sites else ()
    for site in sites:
        recipes = [
            w
            for w in inventory.workloads
            if w.dockerfile == str(Path(site.file).parent / "Dockerfile")
            and w.ownership_origin
            and not w.limits
        ]
        if len(recipes) != 1:
            site = RoutingSite(
                site.file,
                site.line,
                site.destination,
                site.path,
                site.method,
                site.path_partial,
                (*site.limits, "nginx_deployment_ownership_unresolved"),
            )
        else:
            workload = recipes[0]
            sources = [
                r
                for r in image_sources
                if r.image == image_key(workload.image or "")
                and r.dockerfile == workload.dockerfile
                and r.root == workload.application
            ]
            effective = False
            if len(sources) == 1:
                recipe = sources[0]
                facts = read_dockerfile(
                    target,
                    target / recipe.dockerfile,
                    build_args=dict(recipe.build_args),
                    build_context=target / (recipe.build_context or recipe.root),
                )
                effective = effective_nginx_copy(facts, site.file)
            site = RoutingSite(
                site.file,
                site.line,
                site.destination,
                site.path,
                site.method,
                site.path_partial,
                site.limits
                if effective
                else (*site.limits, "nginx_effective_configuration_unresolved"),
                workload.namespace,
            )
        selected_sites.append(site)
    sites = selected_sites
    for ingress in inventory.ingresses:
        path = ingress.public_prefix
        reason = None
        if path is not None:
            path, reason = GatewayRoute(
                "http://unused", None, rewrites=ingress.rewrites
            ).forward_path(path)
        limits = (*ingress.limits, *((reason,) if reason else ()))
        if ingress.service:
            sites.append(
                RoutingSite(
                    ingress.file,
                    next(
                        (
                            n
                            for n, line in enumerate(files.get(ingress.file, "").splitlines(), 1)
                            if ingress.name in line
                        ),
                        1,
                    ),
                    "http://" + ingress.service,
                    path,
                    None,
                    ingress.match != "exact",
                    limits,
                    ingress.namespace,
                    ingress.service_port,
                    "ingress",
                )
            )
    return tuple(bind_route(s, inventory, context, services, configuration, files) for s in sites)
