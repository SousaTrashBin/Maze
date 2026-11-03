"""Adapt one selected Kubernetes context into existing source preparation inputs."""

import re
from dataclasses import dataclass
from pathlib import Path

from orchestrator.core.diagnostics import DiagnosticNotice
from orchestrator.core.discovery.config import environment_spellings
from orchestrator.core.discovery.deployment import GatewayRoute
from orchestrator.core.discovery.deployment_selection import DeploymentSelection
from orchestrator.core.discovery.inventory import BuildModule
from orchestrator.core.discovery.kubernetes import read_kubernetes
from orchestrator.core.discovery.mounted_configuration import configuration_profile
from orchestrator.core.discovery.mounted_quarkus import mounted_quarkus_configuration
from orchestrator.core.discovery.mounted_spring import mounted_spring_configuration


@dataclass(frozen=True, slots=True)
class KubernetesApplication:
    root: str
    environment: tuple[tuple[str, str | None], ...]
    file: str
    inputs: tuple[str, ...]
    configuration_limits: tuple[str, ...] = ()
    unresolved_environment: tuple[str, ...] = ()
    mounted_configuration: bool = False


@dataclass(frozen=True, slots=True)
class KubernetesInputs:
    applications: tuple[KubernetesApplication, ...]
    aliases: tuple[tuple[str, str], ...]
    routes: tuple[GatewayRoute, ...]
    notices: tuple[DiagnosticNotice, ...]


def application_inputs(
    root: Path, scenario: DeploymentSelection, modules: tuple[BuildModule, ...]
) -> KubernetesInputs:
    inventory = read_kubernetes(root, scenarios=(scenario,))
    frameworks = {m.root: m.framework for m in modules}
    applications = []
    owned = {}
    for workload in inventory.workloads:
        application = workload.application
        if application is None:
            continue
        if application in owned:
            raise ValueError(
                "Multiple Kubernetes instances of one source application require separate scenarios"
            )
        framework = frameworks.get(application)
        if framework not in {"spring", "quarkus"}:
            continue
        if set(workload.limits) & {
            "startup_override",
            "dockerfile_startup",
            "dockerfile_environment",
            "workload_ambiguous",
        }:
            raise ValueError("Selected Kubernetes startup or ownership is unresolved")
        env = dict(workload.environment)
        profile_key = "SPRING_PROFILES_ACTIVE" if framework == "spring" else "QUARKUS_PROFILE"
        profile = configuration_profile(root, workload, framework)
        if profile is None:
            raise ValueError("Selected Kubernetes application needs a literal profile")
        env[profile_key] = profile
        inputs = workload.inputs
        if workload.mounts:
            loader = (
                mounted_spring_configuration
                if framework == "spring"
                else mounted_quarkus_configuration
            )
            config = loader(root, workload, profile=profile)
            properties = dict(config.properties)
            inputs = config.inputs
            prefix_keys = (
                (
                    "server.servlet.context-path",
                    "spring.mvc.servlet.path",
                    "spring.webflux.base-path",
                )
                if framework == "spring"
                else (
                    "quarkus.http.root-path",
                    "quarkus.rest.path",
                    "quarkus.resteasy.path",
                    "quarkus.resteasy-reactive.path",
                )
            )
            for prefix_key in prefix_keys:
                names = environment_spellings(prefix_key, framework)
                candidates = {env[n] for n in names if n in env}
                fallback = (
                    next(iter(candidates))
                    if len(candidates) == 1
                    else "/"
                    if not candidates and not config.limits
                    else None
                )
                prefix = properties.get(prefix_key, fallback)
                if (
                    prefix is None
                    or not re.fullmatch(r"/[A-Za-z0-9._~/-]*", prefix)
                    or prefix.startswith("//")
                ):
                    raise ValueError("Selected Kubernetes provider prefix is unresolved")
                for name in names:
                    env.pop(name, None)
                env[re.sub(r"[^A-Za-z0-9]", "_", prefix_key).upper()] = prefix
            env.update(properties)
            for key in (
                "SPRING_CONFIG_LOCATION",
                "SPRING_CONFIG_ADDITIONAL_LOCATION",
                "QUARKUS_CONFIG_LOCATIONS",
            ):
                env.pop(key, None)
            env.pop("SPRING_CONFIG_IMPORT", None)
        env = {k: v for k, v in env.items() if v is None or not any(c in v for c in "\r\n\0")}
        owned[application] = workload.id
        applications.append(
            KubernetesApplication(
                application,
                tuple(sorted((k, v) for k, v in env.items() if v is not None)),
                workload.file,
                tuple(i.path for i in inputs),
                unresolved_environment=tuple(k for k, v in env.items() if v is None),
                configuration_limits=("environment_source_unresolved",)
                if workload.environment_unknown_prefixes and not workload.mounts
                else (),
                mounted_configuration=bool(workload.mounts),
            )
        )
    aliases: list[tuple[str, str]] = []
    by_id = {w.id: w.application for w in inventory.workloads}
    for service in inventory.services:
        roots = {by_id.get(t) for t in service.targets}
        if (
            len(roots) == 1
            and None not in roots
            and not {"external_service", "selector_ambiguous", "service_ambiguous"}.intersection(
                service.limits
            )
        ):
            application = next(iter(roots))
            assert application is not None
            aliases.extend((alias, application) for alias in service.aliases)
    routes = []
    notices = []
    for ingress in inventory.ingresses:
        if (
            not ingress.limits
            and ingress.public_prefix is not None
            and ingress.host is not None
            and re.fullmatch(r"[A-Za-z0-9.-]+", ingress.host)
            and len(ingress.applications) == 1
            and ingress.applications[0] in owned
        ):
            routes.append(
                GatewayRoute(
                    "http://" + ingress.host + ingress.public_prefix,
                    ingress.applications[0],
                    rewrites=ingress.rewrites,
                    match=ingress.match,
                )
            )
        else:
            notices.append(
                DiagnosticNotice(
                    "prepare.ingress-unresolved",
                    "Ingress route remains unresolved",
                    (ingress.file,),
                    "Review controller, host, backend and path transformation declarations in doctor output.",
                )
            )
    return KubernetesInputs(
        tuple(applications), tuple(sorted(set(aliases))), tuple(routes), tuple(notices)
    )
