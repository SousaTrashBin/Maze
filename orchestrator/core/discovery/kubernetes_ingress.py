"""Declared Ingress backends and bounded, explicitly identified controller rewrites."""

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from orchestrator.core.discovery.deployment import ContextInput, PathRewrite

if TYPE_CHECKING:
    from orchestrator.core.discovery.kubernetes import (
        KubernetesServiceBinding,
        KubernetesWorkload,
        _Resource,
    )


@dataclass(frozen=True, slots=True)
class KubernetesIngressRoute:
    scenario_id: str
    namespace: str
    name: str
    file: str
    host: str | None
    path: str | None
    path_type: str | None
    default_backend: bool
    service: str | None
    service_port: int | str | None
    resolved_port: int | None
    applications: tuple[str, ...]
    inputs: tuple[ContextInput, ...]
    limits: tuple[str, ...]
    public_prefix: str | None = None
    match: str = "prefix"
    rewrites: tuple[PathRewrite, ...] = ()


def _rows(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise ValueError("Kubernetes Ingress paths require a list of mappings")
    return value


def ingress_routes(
    resources: tuple["_Resource", ...],
    services: tuple["KubernetesServiceBinding", ...],
    workloads: tuple["KubernetesWorkload", ...],
) -> tuple[KubernetesIngressRoute, ...]:
    from orchestrator.core.discovery.kubernetes import _mapping

    result = []
    for resource in resources:
        if resource.kind != "Ingress":
            continue
        spec = _mapping(resource.body.get("spec"))
        metadata = _mapping(resource.body.get("metadata"))
        annotations = _mapping(metadata.get("annotations"))
        classes = [
            c
            for c in resources
            if c.scenario.id == resource.scenario.id
            and c.kind == "IngressClass"
            and c.name == spec.get("ingressClassName")
        ]
        nginx = (
            len(classes) == 1
            and _mapping(classes[0].body.get("spec")).get("controller") == "k8s.io/ingress-nginx"
        )
        paths: list[tuple[Any, dict[str, Any], bool]] = []
        if "defaultBackend" in spec:
            paths.append((None, {"backend": spec["defaultBackend"]}, True))
        for rule in _rows(spec.get("rules")):
            http = _mapping(rule.get("http"))
            paths.extend((rule.get("host"), p, False) for p in _rows(http.get("paths")))
        if not paths:
            paths.append((None, {}, False))
        for host, row, default in paths:
            limits: set[str] = set()
            modeled = (
                {
                    "nginx.ingress.kubernetes.io/rewrite-target",
                    "nginx.ingress.kubernetes.io/use-regex",
                }
                if nginx
                else set()
            )
            if set(annotations) - modeled:
                limits.add("ingress_annotations_unmodeled")
            path, path_type = row.get("path"), row.get("pathType")
            public_prefix = (
                path
                if isinstance(path, str) and re.fullmatch(r"/[A-Za-z0-9._~/-]*", path)
                else None
            )
            match = "exact" if path_type == "Exact" else "prefix"
            rewrites: tuple[PathRewrite, ...] = ()
            rewrite = annotations.get("nginx.ingress.kubernetes.io/rewrite-target")
            regex = annotations.get("nginx.ingress.kubernetes.io/use-regex", "false")
            if nginx and (rewrite is not None or regex != "false"):
                capture = (
                    re.fullmatch(r"(/[A-Za-z0-9_~/-]+)\(/\|\$\)\(\.\*\)", path)
                    if isinstance(path, str)
                    else None
                )
                if (
                    capture
                    and regex == "true"
                    and path_type == "ImplementationSpecific"
                    and isinstance(rewrite, str)
                    and re.fullmatch(r"/(?:[A-Za-z0-9._~-]+/)*\$2", rewrite)
                    and not capture[1].endswith("/")
                ):
                    public_prefix = capture[1].rstrip("/")
                    match = "insensitive_prefix"
                    rewrites = (PathRewrite("strip_prefix_ci", public_prefix),)
                    prefix = rewrite[:-2].rstrip("/")
                    if prefix:
                        rewrites += (PathRewrite("add_prefix", prefix),)
                elif (
                    public_prefix is not None
                    and "." not in public_prefix
                    and regex == "false"
                    and isinstance(rewrite, str)
                    and re.fullmatch(r"/[A-Za-z0-9._~/-]*", rewrite)
                ):
                    match = "insensitive_startswith"
                    rewrites = (PathRewrite("replace_path", rewrite),)
                else:
                    limits.add("ingress_rewrite_unsupported")
            if public_prefix is not None and (
                "//" in public_prefix or any(p in {".", ".."} for p in public_prefix.split("/"))
            ):
                limits.add("ingress_path_unsupported")
            if not default and (
                not isinstance(path, str)
                or not path.startswith("/")
                or not isinstance(path_type, str)
                or path_type not in {"Exact", "Prefix"}
                and not rewrites
            ):
                limits.add("ingress_path_unsupported")
            if host is not None and not isinstance(host, str):
                host = None
                limits.add("ingress_host_unsupported")
            backend = _mapping(row.get("backend"))
            service = _mapping(backend.get("service"))
            name = service.get("name")
            port = _mapping(service.get("port"))
            selected_port = (
                port.get("name")
                if set(port) == {"name"}
                else port.get("number")
                if set(port) == {"number"}
                else None
            )
            if not isinstance(name, str) or not name or backend.get("resource") is not None:
                name = None
                limits.add("ingress_backend_unsupported")
            if not (
                isinstance(selected_port, str)
                and selected_port
                or type(selected_port) is int
                and 1 <= selected_port <= 65535
            ):
                selected_port = None
                limits.add("ingress_port_unsupported")
            matches = [
                s
                for s in services
                if s.scenario_id == resource.scenario.id
                and s.namespace == resource.namespace
                and s.name == name
            ]
            resolved = None
            applications: tuple[str, ...] = ()
            inputs = list(resource.scenario.inputs)
            if nginx:
                inputs.extend(i for c in classes for i in c.scenario.inputs)
            if nginx and any(
                other.kind == "Ingress"
                and other.scenario.id == resource.scenario.id
                and (other.file, other.ordinal) != (resource.file, resource.ordinal)
                and any(
                    r.get("host") == host
                    for r in _rows(_mapping(other.body.get("spec")).get("rules"))
                )
                for other in resources
            ):
                limits.add("ingress_host_routing_ambiguous")
            if len(matches) != 1:
                limits.add(
                    "ingress_service_missing" if not matches else "ingress_service_ambiguous"
                )
            else:
                service_binding = matches[0]
                candidates = (
                    [
                        p
                        for p in service_binding.ports
                        if (
                            p.name == selected_port
                            if isinstance(selected_port, str)
                            else p.port == selected_port
                        )
                    ]
                    if selected_port is not None
                    else []
                )
                if len(candidates) != 1:
                    limits.add(
                        "ingress_port_missing" if not candidates else "ingress_port_ambiguous"
                    )
                else:
                    binding = candidates[0]
                    resolved, applications = binding.port, binding.applications
                    if binding.limits or service_binding.limits:
                        limits.add("ingress_backend_partial")
                    target_ids = {t.workload_id for t in binding.targets}
                    inputs.extend(i for w in workloads if w.id in target_ids for i in w.inputs)
            result.append(
                KubernetesIngressRoute(
                    resource.scenario.id,
                    resource.namespace,
                    resource.name,
                    resource.file,
                    host,
                    path if isinstance(path, str) else None,
                    path_type if isinstance(path_type, str) else None,
                    default,
                    name,
                    selected_port,
                    resolved,
                    applications,
                    tuple(dict.fromkeys(inputs)),
                    tuple(sorted(limits)),
                    public_prefix,
                    match,
                    rewrites,
                )
            )
    return tuple(result)
