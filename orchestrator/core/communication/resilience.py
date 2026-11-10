"""Bounded direct-client protection evidence, never inferred from missing annotations."""

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.communication.http import RestExtraction
from orchestrator.core.contracts.protobuf import ProtoContract, ProtoService, parse_proto
from orchestrator.core.discovery.config import ABSENT_VALUE, environment_spellings, read_config
from orchestrator.core.discovery.deployment import ServiceContext, current_context
from orchestrator.core.discovery.maven import MavenProject, projects
from orchestrator.core.discovery.property_resolution import configuration_barrier
from orchestrator.core.discovery.resolution import expand
from orchestrator.core.discovery.services import IGNORED, Service, owner
from orchestrator.core.java.models import (
    JavaAnnotation,
    JavaClient,
    JavaClientMethod,
    JavaFacts,
    JavaGrpcKind,
)

MP = "org.eclipse.microprofile.faulttolerance."


@dataclass(frozen=True, slots=True)
class ProtectionEvidence:
    kind: str
    file: str
    line: int
    key: str
    detail: str


@dataclass(frozen=True, slots=True)
class ClientResilience:
    source: str
    destination: str | None
    file: str
    line: int
    column: int
    declaration_line: int
    client: str
    operation: str
    framework: str
    timeout: bool | None
    circuit_breaker: bool | None
    evidence: tuple[ProtectionEvidence, ...]
    coverage: tuple[str, ...]

    @property
    def evidence_id(self) -> str:
        return (
            "operation-"
            + hashlib.sha256(
                f"{self.source}\0{self.file}\0{self.line}\0{self.column}".encode()
            ).hexdigest()
        )


@dataclass(frozen=True, slots=True)
class _Setting:
    value: str | None
    absent: bool
    evidence: tuple[ProtectionEvidence, ...]
    gap: str | None = None


def _timeout_state(value: str | None, maximum: int) -> bool | None:
    if value is None or not re.fullmatch(r"[0-9]+", value):
        return None
    digits = value.lstrip("0") or "0"
    if len(digits) > len(str(maximum)) or int(digits) > maximum:
        return None
    return digits != "0"


def _setting(config: dict[str, str], selection: ServiceContext | None, key: str) -> _Setting:
    if selection is None or configuration_barrier(config):
        return _Setting(
            None, False, (), f"{key}: deployment selection missing or configuration unsupported."
        )
    environment = dict(selection.environment)
    names = environment_spellings(key, selection.framework)
    if any(name not in environment for name in names):
        return _Setting(None, False, (), f"{key}: relevant environment override is unknown.")
    provided = {environment[name] for name in names if environment[name] is not None}
    if len(provided) > 1:
        return _Setting(None, False, (), f"{key}: environment aliases conflict.")
    value = next(iter(provided)) if provided else config.get(key)
    if selection.framework == "spring" and not provided:
        normalized = re.sub(r"[-_]", "", key).lower()
        values = {
            value
            for name, value in config.items()
            if re.sub(r"[-_]", "", name).lower() == normalized
        }
        if len(values) > 1:
            return _Setting(None, False, (), f"{key}: relaxed configuration aliases conflict.")
        value = next(iter(values)) if values else None
    evidence = tuple(
        ProtectionEvidence(
            "environment" if provided else "selected-configuration",
            file,
            0,
            key,
            "Supplied override"
            if provided
            else "Reviewed configuration and explicitly absent overrides",
        )
        for file in ((selection.root,) if provided else selection.config_files or (selection.root,))
    )
    if value is None and "maze.unknown-configuration-source" in config:
        return _Setting(None, False, evidence, f"{key}: configuration source remains unresolved.")
    if value is None or value == ABSENT_VALUE:
        return _Setting(None, True, evidence)
    value = expand(config, value)
    if any(c in value for c in "${}#"):
        return _Setting(
            None, False, evidence, f"{key}: placeholder cycle, unknown value or conflict."
        )
    return _Setting(value, False, evidence)


def _first(
    config: dict[str, str],
    selection: ServiceContext | None,
    keys: tuple[str, ...],
    default: str | None = None,
) -> _Setting:
    evidence: list[ProtectionEvidence] = []
    for key in keys:
        setting = _setting(config, selection, key)
        evidence.extend(setting.evidence)
        if not setting.absent:
            return _Setting(setting.value, False, tuple(evidence), setting.gap)
    if default is not None:
        evidence.append(
            ProtectionEvidence(
                "versioned-default",
                selection.root if selection else "",
                0,
                keys[-1],
                "Verified framework default",
            )
        )
    return _Setting(default, default is None, tuple(evidence))


def _boolean(setting: _Setting) -> bool | None:
    return {"true": True, "false": False}.get(setting.value.lower()) if setting.value else None


def _literal(annotation: JavaAnnotation, *keys: str) -> str | None:
    for key in keys:
        match = re.search(rf'(?:^|,\s*){key}\s*=\s*"([^"\\]*)"', annotation.arguments)
        if match:
            return match[1]
    return None


def _annotation(annotations: tuple[JavaAnnotation, ...], qualified: str) -> JavaAnnotation | None:
    return next((a for a in annotations if a.qualified_name == qualified), None)


def _supported(project: MavenProject | None, framework: str) -> bool:
    if project is None:
        return False
    if framework == "quarkus":
        modeled = {
            "quarkus-rest-client",
            "quarkus-rest-client-jackson",
            "quarkus-smallrye-fault-tolerance",
        }
        if any(
            d.group_id == "io.quarkus"
            and d.artifact_id in modeled
            and d.version not in {"", "3.32.2"}
            for d in project.dependencies
        ):
            return False
        return any(
            d.group_id in {"io.quarkus", "io.quarkus.platform"}
            and d.artifact_id == "quarkus-bom"
            and d.version == "3.32.2"
            and d.scope == "import"
            for d in project.managed_dependencies
        ) and any(
            d.group_id == "io.quarkus"
            and d.artifact_id in {"quarkus-rest-client", "quarkus-rest-client-jackson"}
            and d.scope in {"compile", "runtime"}
            for d in project.dependencies
        )
    versions = {
        d.coordinates: d.version for d in project.dependencies if d.scope in {"compile", "runtime"}
    }
    return (
        versions.get(("org.springframework.cloud", "spring-cloud-openfeign-core")) == "4.3.0"
        and versions.get(("io.github.openfeign", "feign-core")) == "13.6"
    )


def _quarkus_strategy(
    client: JavaClient,
    method: JavaClientMethod,
    strategy: str,
    config: dict[str, str],
    selection: ServiceContext | None,
    enabled: _Setting,
) -> tuple[bool | None, tuple[ProtectionEvidence, ...], str | None]:
    method_annotation = _annotation(method.annotations, MP + strategy)
    annotation = method_annotation or _annotation(client.annotations, MP + strategy)
    ident = client.qualified_name + ("/" + method.name if method_annotation else "")
    native = "circuit-breaker" if strategy == "CircuitBreaker" else "timeout"
    keys = (
        f"quarkus.fault-tolerance.{ident}.{native}.enabled",
        f"{ident}/{strategy}/enabled",
        f"quarkus.fault-tolerance.global.{native}.enabled",
        f"{strategy}/enabled",
    )
    setting = _first(config, selection, keys, "true")
    evidence = (*enabled.evidence, *setting.evidence)
    if annotation:
        evidence += (
            ProtectionEvidence(
                "annotation",
                client.file,
                annotation.line,
                annotation.qualified_name,
                "Method annotation" if method_annotation else "Class annotation",
            ),
        )
    global_enabled, strategy_enabled = _boolean(enabled), _boolean(setting)
    if global_enabled is False or strategy_enabled is False:
        return False, evidence, None
    if global_enabled is not True or strategy_enabled is not True:
        return (
            None,
            evidence,
            enabled.gap or setting.gap or f"{strategy}: invalid enablement value.",
        )
    if annotation is None:
        return (
            None,
            evidence,
            f"{strategy}: no qualified annotation; absence of other guards is not established.",
        )
    if strategy == "Timeout":
        literal = re.search(r"(?:^|,\s*)value\s*=\s*(\d+)[lL]?(?:,|$)", annotation.arguments)
        duration = _first(
            config,
            selection,
            (
                f"quarkus.fault-tolerance.{ident}.timeout.value",
                f"{ident}/Timeout/value",
                "quarkus.fault-tolerance.global.timeout.value",
                "Timeout/value",
            ),
            literal[1] if literal else "1000" if not annotation.arguments else None,
        )
        evidence += duration.evidence
        if _timeout_state(duration.value, 2**63 - 1) is not True:
            return (
                None,
                evidence,
                duration.gap or "Timeout: unsupported annotation/configuration duration.",
            )
    return True, evidence, None


def _quarkus_protection(
    client: JavaClient,
    method: JavaClientMethod,
    annotation: JavaAnnotation,
    project: MavenProject | None,
    config: dict[str, str],
    selection: ServiceContext | None,
    evidence: list[ProtectionEvidence],
    gaps: list[str],
) -> tuple[bool | None, bool | None]:
    timeout: bool | None = None
    breaker: bool | None = None
    enabled = _first(
        config,
        selection,
        ("quarkus.fault-tolerance.enabled", "MP_Fault_Tolerance_NonFallback_Enabled"),
        "true",
    )
    feature = project is not None and any(
        d.coordinates == ("io.quarkus", "quarkus-smallrye-fault-tolerance")
        and d.scope in {"compile", "runtime"}
        for d in project.dependencies
    )
    if feature:
        breaker, provenance, gap = _quarkus_strategy(
            client, method, "CircuitBreaker", config, selection, enabled
        )
        evidence.extend(provenance)
        if gap:
            gaps.append(gap)
        timeout, provenance, gap = _quarkus_strategy(
            client, method, "Timeout", config, selection, enabled
        )
        evidence.extend(provenance)
        if gap:
            gaps.append(gap)
    else:
        gaps.append("Fault-tolerance extension is not established; guard protection is unknown.")
    alias = _literal(annotation, "configKey")
    names = tuple(
        dict.fromkeys(
            n
            for n in (
                alias,
                client.qualified_name,
                client.qualified_name.rsplit(".", 1)[-1],
            )
            if n
        )
    )
    read = _first(
        config,
        selection,
        (
            *tuple(f"quarkus.rest-client.{n}.read-timeout" for n in names),
            *tuple(f"{n}/mp-rest/readTimeout" for n in names),
            "quarkus.rest-client.read-timeout",
        ),
        "30000",
    )
    native_values = {
        expand(config, config[key])
        for n in names
        if (key := f"quarkus.rest-client.{n}.read-timeout") in config
    }
    mp_values = {
        expand(config, config[key]) for n in names if (key := f"{n}/mp-rest/readTimeout") in config
    }
    if len(native_values) > 1 or not native_values and len(mp_values) > 1:
        read = _Setting(
            None, False, read.evidence, "REST read timeout: conflicting client aliases."
        )
    evidence.extend(read.evidence)
    # Quarkus 3.32.2 uses Vert.x 4.5.25: zero read timeout installs no idle timer.
    read_state = _timeout_state(read.value, 2**63 - 1)
    if read_state is True:
        timeout = True
    elif timeout is not True:
        if read_state is False and timeout is False:
            timeout = False
        else:
            gaps.append(read.gap or "REST read timeout or annotation protection is unknown.")
            timeout = None
    return timeout, breaker


def _spring_protection(
    annotation: JavaAnnotation,
    project: MavenProject | None,
    config: dict[str, str],
    selection: ServiceContext | None,
    evidence: list[ProtectionEvidence],
    gaps: list[str],
) -> tuple[bool | None, bool | None]:
    timeout: bool | None = None
    breaker: bool | None = None
    alias = _literal(annotation, "contextId", "name", "value")
    default_name = _first(
        config, selection, ("spring.cloud.openfeign.client.default-config",), "default"
    )
    refresh = _first(config, selection, ("spring.cloud.openfeign.client.refresh-enabled",), "false")
    evidence.extend(refresh.evidence)
    precedence = _first(
        config,
        selection,
        ("spring.cloud.openfeign.client.default-to-properties",),
        "true",
    )
    evidence.extend((*default_name.evidence, *precedence.evidence))
    if (
        alias is None
        or default_name.value != "default"
        or _boolean(precedence) is not True
        or _boolean(refresh) is not False
    ):
        gaps.append(
            "Feign client identity, default configuration name or property precedence is unknown/customized."
        )
    else:
        read = _first(
            config,
            selection,
            (
                f"spring.cloud.openfeign.client.config.{alias}.readTimeout",
                f"spring.cloud.openfeign.client.config.{default_name.value}.readTimeout",
            ),
            "60000",
        )
        evidence.extend(read.evidence)
        timeout = _timeout_state(read.value, 2**31 - 1)
        if timeout is None:
            gaps.append(read.gap or "Feign read timeout: invalid duration.")
    cb = _first(config, selection, ("spring.cloud.openfeign.circuitbreaker.enabled",), "false")
    evidence.extend(cb.evidence)
    flag = _boolean(cb)
    if flag is False:
        breaker = False
    elif (
        flag is True
        and project is not None
        and any(
            d.group_id == "org.springframework.cloud"
            and d.artifact_id == "spring-cloud-starter-circuitbreaker-resilience4j"
            and d.scope in {"compile", "runtime"}
            for d in project.dependencies
        )
    ):
        breaker = True
    else:
        gaps.append(cb.gap or "Feign circuit-breaker enablement/feature dependency is unknown.")
    return timeout, breaker


def extract_resilience(
    target: Path,
    services: tuple[Service, ...],
    java: JavaFacts,
    rest: RestExtraction,
    *,
    cache: ExtractionCache | None = None,
    proto_files: Mapping[str, str] | None = None,
) -> tuple[ClientResilience, ...]:
    context = current_context(target, cache=cache)
    modules = tuple(projects(target, cache=cache))
    roots = {s.name: target / s.root for s in services}
    methods = {(c.file, m.first, m.column): (c, m) for c in java.clients for m in c.methods}
    facts = list(_grpc_resilience(services, java, proto_files or {}))
    seen = set()
    for operation in rest.operations:
        location = (operation.file, operation.line, operation.column)
        if location in seen or location not in methods:
            continue
        seen.add(location)
        client, method = methods[location]
        directory = roots[operation.source]
        selection = context.service_for(directory) if context else None
        candidates = [
            (p, project)
            for p, project in modules
            if (target / client.file).is_relative_to(p.parent)
        ]
        project = max(candidates, key=lambda pair: len(pair[0].parts))[1] if candidates else None
        quarkus = _annotation(
            client.annotations, "org.eclipse.microprofile.rest.client.inject.RegisterRestClient"
        )
        spring = _annotation(client.annotations, "org.springframework.cloud.openfeign.FeignClient")
        framework = "quarkus" if quarkus else "spring" if spring else "unknown"
        gaps: list[str] = []
        evidence: list[ProtectionEvidence] = []
        timeout: bool | None = None
        breaker: bool | None = None
        custom = [
            c
            for c in java.customizations
            if c.detail.startswith("Resilience customization:")
            and owner(c.file, services) == operation.source
        ]
        if (
            quarkus
            and (key := _literal(quarkus, "configKey")) is not None
            and not re.fullmatch(r"[\w.-]+", key)
        ):
            gaps.append("Unsupported REST-client configuration key expression.")
        config = read_config(directory, cache=cache)
        if any(
            key.startswith("smallrye.faulttolerance.")
            or key.endswith(
                (".capabilities", ".request-interceptors", ".requestInterceptors", ".providers")
            )
            for key in config
        ):
            gaps.append("Unmodeled configuration customization or fault-tolerance relocation.")
        if (
            project is not None
            and framework == "spring"
            and any(
                d.group_id
                in {
                    "io.github.openfeign",
                    "com.squareup.okhttp3",
                    "org.apache.httpcomponents.client5",
                }
                and d.artifact_id not in {"feign-core"}
                for d in project.dependencies
            )
        ):
            gaps.append(
                "Custom or alternative Feign transport dependency is outside the versioned model."
            )
        if any(
            a.name in {"Timeout", "CircuitBreaker", "TimeLimiter", "ApplyGuard"}
            and (
                framework != "quarkus"
                or a.qualified_name not in {MP + "Timeout", MP + "CircuitBreaker"}
            )
            for a in (*client.annotations, *method.annotations)
        ):
            gaps.append(
                "Unmodeled or unresolved guard annotation; effective protection is unknown."
            )
        if (
            gaps
            or framework == "unknown"
            or client.inherited
            or not client.qualified_name
            or custom
            or not _supported(project, framework)
            or selection is None
            or selection.framework != framework
        ):
            gaps.append(
                "Unsupported framework/version, inherited interface, unresolved annotation identity, missing deployment selection or client customization."
            )
            gaps.extend(c.detail for c in custom)
        else:
            evidence.append(
                ProtectionEvidence(
                    "build",
                    next(
                        p.relative_to(target).as_posix()
                        for p, value in candidates
                        if value is project
                    ),
                    0,
                    framework,
                    "Quarkus 3.32.2" if quarkus else "OpenFeign 4.3.0 / Feign 13.6",
                )
            )
            config = read_config(directory, cache=cache)
            if quarkus:
                timeout, breaker = _quarkus_protection(
                    client, method, quarkus, project, config, selection, evidence, gaps
                )
            else:
                assert spring is not None
                timeout, breaker = _spring_protection(
                    spring, project, config, selection, evidence, gaps
                )
        facts.append(
            ClientResilience(
                operation.source,
                operation.destination,
                operation.file,
                operation.line,
                operation.column,
                client.line,
                client.qualified_name,
                method.name,
                framework,
                timeout,
                breaker,
                tuple(dict.fromkeys(evidence)),
                tuple(dict.fromkeys(gaps)),
            )
        )
    return tuple(facts)


def _grpc_resilience(
    services: tuple[Service, ...], java: JavaFacts, proto_files: Mapping[str, str]
) -> tuple[ClientResilience, ...]:
    if not java.grpc_calls:
        return ()
    declarations: dict[str, list[tuple[ProtoContract, ProtoService]]] = {}
    for file, text in sorted(proto_files.items()):
        if any(part in IGNORED or part.startswith(".") for part in Path(file).parts):
            continue
        parsed = parse_proto(Path(file), file, owner(file, services) or "", text=text)
        if parsed.contract is None:
            continue
        contract = parsed.contract
        for service in contract.services:
            if re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", service.name):
                qualified = (
                    (contract.java_package or contract.package) + "." + service.name + "Grpc"
                )
                declarations.setdefault(qualified, []).append((contract, service))
    facts = []
    for call in java.grpc_calls:
        source = owner(call.file, services)
        if source is None:
            continue
        matches = declarations.get(call.service_type, [])
        evidence = [
            ProtectionEvidence(
                "grpc-source", call.file, call.line, call.service_type, call.kind.value
            )
        ]
        timeout = None
        gaps = [
            "Java gRPC source site; effective channel/interceptor/wrapper/context protection and circuit breaker are unknown."
        ]
        if call.kind is not JavaGrpcKind.CHANNEL:
            method = None
            if len(matches) == 1:
                contract, service = matches[0]
                methods = [
                    m
                    for m in service.methods
                    if re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", m.name)
                    and m.name[0].lower() + m.name[1:] == call.name
                ]
                if len(methods) == 1:
                    method = methods[0]
                if call.kind is JavaGrpcKind.STUB or method is not None:
                    evidence.append(
                        ProtectionEvidence(
                            "local-protobuf",
                            contract.file,
                            method.line if method else 0,
                            contract.package + "." + service.name,
                            method.name
                            if method
                            else "Source service declaration; deployed owner unknown",
                        )
                    )
                    if call.kind is JavaGrpcKind.RPC and call.deadline_line is not None:
                        timeout = True
                        evidence.append(
                            ProtectionEvidence(
                                "grpc-deadline",
                                call.file,
                                call.deadline_line,
                                "local-deadline",
                                "Explicit positive literal local deadline; effective external protection remains unknown",
                            )
                        )
                        gaps.append(
                            f"Local deadline source witness at {call.file}:{call.deadline_line}; this establishes only the explicit local deadline."
                        )
            if not any(e.kind == "local-protobuf" for e in evidence):
                gaps.append(
                    "No unambiguous local protobuf service/method matches the Java declaration; RPC qualification and deadline semantics remain unknown."
                )
        facts.append(
            ClientResilience(
                source,
                None,
                call.file,
                call.line,
                call.column,
                call.line,
                call.service_type,
                call.name,
                "grpc",
                timeout,
                None,
                tuple(evidence),
                tuple(gaps),
            )
        )
    return tuple(facts)
