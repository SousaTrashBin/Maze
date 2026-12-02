"""Supporting review candidates for catalog smells detected by MSANose and MARS.

Each rule follows the cited paper; thresholds are stated in the finding. Candidates ask for
review and never establish an architectural defect on their own.
"""

import math
import re
import statistics
from collections import defaultdict
from dataclasses import replace
from pathlib import PurePosixPath

import yaml

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.application import ApplicationModel
from orchestrator.core.communication.topology import call_graph
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.compose import COMPOSE_NAMES
from orchestrator.core.discovery.declarations import DeclarationKind
from orchestrator.core.discovery.health import HealthState
from orchestrator.core.discovery.inventory import ModuleRole
from orchestrator.core.discovery.observability import ObservabilityKind
from orchestrator.core.discovery.services import owner
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.logical_analysis.graph.base import GraphAnalysisValidator
from orchestrator.logical_analysis.infrastructure.base import InfraAnalysisValidator

MSANOSE = "MSANose (Walker et al., Applied Sciences 2020)"
MARS = "MARS (Tighilt et al., JSS 2023)"


def _candidate(rule: RuleId, file: str, issue: str, *details: str) -> Violation:
    return Violation(
        severity=Severity.WARNING,
        rule_id=rule,
        file=file,
        line_number=0,
        line_content="",
        issue=issue,
        details=details,
    )


def _gap(detail: str) -> CoverageIssue:
    return CoverageIssue(CoverageReason.UNSUPPORTED, ".", 0, detail)


def _service_dependencies(model: ApplicationModel) -> tuple[dict[str, set[str]], list[str]]:
    """Maven dependency coordinates per application service, and services without Maven data."""
    names = {service.name for service in model.services}
    found: dict[str, set[str]] = defaultdict(set)
    for module in model.modules:
        service = owner(module.path, model.services)
        if service in names:
            found[service].update(f"{d.group_id}:{d.artifact_id}" for d in module.dependencies)
    missing = sorted(names - set(found))
    return found, missing


class EsbUsageValidator(GraphAnalysisValidator):
    """MSANose §5.1: a hub connected to nearly all services with balanced in/out calls."""

    check_id = LogicalCheckId.ESB_USAGE
    specificity_name = "ESB usage"
    description = "Review services that relay calls between nearly all other services."
    connectivity = 0.8
    balance = 0.5

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        graph = call_graph(model)
        services = sorted(graph.nodes)
        if len(services) < 3:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="ESB detection needs at least three services.",
            )
        findings = []
        for service in services:
            incoming = {u for u in graph.predecessors(service) if u != service}
            outgoing = {v for v in graph.successors(service) if v != service}
            linked = incoming | outgoing
            if (
                incoming
                and outgoing
                and len(linked) >= math.ceil(self.connectivity * (len(services) - 1))
                and min(len(incoming), len(outgoing)) / max(len(incoming), len(outgoing))
                >= self.balance
            ):
                findings.append(
                    _candidate(
                        RuleId.ESB_USAGE,
                        service,
                        f"ESB usage candidate: {service} calls {len(outgoing)} and is called by {len(incoming)} of {len(services) - 1} other services.",
                        f"Rule after {MSANOSE}: links at least {self.connectivity:.0%} of the other services, with in/out call counts within a ratio of {self.balance}.",
                    )
                )
        return self.graph_result(graph, findings)


# Framework families per layer, keyed by Maven coordinate prefix (MSANose §5.2 tallies standards
# per layer). Unknown dependencies are not counted.
_PRESENTATION = {
    "org.springframework.boot:spring-boot-starter-web": "Spring MVC",
    "org.springframework.boot:spring-boot-starter-webflux": "Spring WebFlux",
    "org.springframework.boot:spring-boot-starter-jersey": "Jersey",
    "io.quarkus:quarkus-resteasy": "RESTEasy",
    "io.quarkus:quarkus-rest": "Quarkus REST",
    "org.glassfish.jersey": "Jersey",
    "org.apache.cxf": "Apache CXF",
    "io.micronaut:micronaut-http": "Micronaut HTTP",
}
_DATA = {
    "org.springframework.boot:spring-boot-starter-data-jpa": "JPA",
    "org.hibernate": "JPA",
    "io.quarkus:quarkus-hibernate-orm": "JPA",
    "org.springframework.boot:spring-boot-starter-data-mongodb": "MongoDB",
    "io.quarkus:quarkus-mongodb": "MongoDB",
    "org.mongodb": "MongoDB",
    "org.springframework.boot:spring-boot-starter-data-redis": "Redis",
    "org.springframework.boot:spring-boot-starter-data-cassandra": "Cassandra",
    "org.springframework.boot:spring-boot-starter-jdbc": "JDBC",
    "org.mybatis": "MyBatis",
    "org.springframework.boot:spring-boot-starter-data-elasticsearch": "Elasticsearch",
    "org.springframework.boot:spring-boot-starter-data-neo4j": "Neo4j",
}


def _families(coordinates: set[str], table: dict[str, str]) -> set[str]:
    return {family for prefix, family in table.items() for c in coordinates if c.startswith(prefix)}


class TooManyStandardsValidator(InfraAnalysisValidator):
    """MSANose §5.2: more than two standards in one layer across the application's services."""

    check_id = LogicalCheckId.TOO_MANY_STANDARDS
    specificity_name = "Too many standards"
    description = "Review layers that use more than two framework standards across services."
    threshold = 2

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        dependencies, missing = _service_dependencies(model)
        coverage = (
            [
                _gap(
                    f"Maven dependencies are unavailable for {', '.join(missing)}; their standards are not counted."
                )
            ]
            if missing
            else []
        )
        frameworks = {
            module.framework
            for module in model.application_inventory
            if module.role is ModuleRole.APPLICATION and module.framework
        }
        layers = {
            "presentation": set().union(
                *(_families(d, _PRESENTATION) for d in dependencies.values())
            ),
            "business": frameworks,
            "data": set().union(*(_families(d, _DATA) for d in dependencies.values())),
        }
        findings = [
            _candidate(
                RuleId.TOO_MANY_STANDARDS,
                ".",
                f"Too many standards candidate: the {layer} layer uses {len(found)} standards ({', '.join(sorted(found))}).",
                f"Rule after {MSANOSE}: more than {self.threshold} standards in one layer; only recognized Maven coordinates and detected frameworks are counted.",
            )
            for layer, found in layers.items()
            if len(found) > self.threshold
        ]
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=tuple(findings),
            coverage=tuple(coverage),
        )


_FRONT_END = {".html", ".htm", ".jsp", ".jsx", ".tsx", ".vue", ".css", ".scss", ".ftl", ".vm"}
_BUSINESS = re.compile(
    r"(?m)^\s*@(?:org\.springframework\.stereotype\.)?Service\b|^\s*@ApplicationScoped\b"
)
_DATA_LAYER = re.compile(
    r"(?m)^\s*@(?:jakarta\.persistence\.|javax\.persistence\.)?Entity\b|^\s*@Document\b|^\s*@Repository\b"
    r"|\bextends\s+(?:Jpa|Crud|Mongo|PagingAndSorting)Repository\b"
)


def _layer_counts(model: ApplicationModel) -> dict[str, dict[str, int]]:
    """Front-end files, service objects and entity/repository objects per service (MSANose §5.3)."""
    names = [service.name for service in model.services]
    counts: dict[str, dict[str, int]] = {
        layer: dict.fromkeys(names, 0) for layer in ("presentation", "business", "data")
    }
    # A gateway or UI edge service serving the front end is a design choice, not a layer split.
    gateways = {
        owner(witness.file, model.services)
        for fact in model.declarations
        if fact.kind is DeclarationKind.GATEWAY
        for witness in fact.witnesses
    }
    for file, text in model.source_files.items():
        service = owner(file, model.services)
        if service not in counts["data"] or "/test/" in f"/{file}":
            continue
        suffix = PurePosixPath(file).suffix.lower()
        if suffix in _FRONT_END:
            counts["presentation"][service] += service not in gateways
        elif suffix in {".java", ".kt"}:
            counts["business"][service] += bool(_BUSINESS.search(text))
            counts["data"][service] += bool(_DATA_LAYER.search(text))
    return counts


class WrongCutsValidator(InfraAnalysisValidator):
    """MSANose §5.3: a service whose layer artifacts are an outlier above mean + 2σ."""

    check_id = LogicalCheckId.WRONG_CUTS
    specificity_name = "Wrong cuts"
    description = "Review services whose artifacts concentrate in one technical layer."
    minimum = 5
    dominance = 0.6

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        if len(model.services) < 3:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="Wrong-cut outliers need at least three services.",
            )
        findings = []
        counts = _layer_counts(model)
        totals = {name: sum(layer[name] for layer in counts.values()) for name in counts["data"]}
        for layer, per_service in counts.items():
            values = list(per_service.values())
            mean, spread = statistics.mean(values), statistics.stdev(values)
            limit = mean + 2 * spread
            for service, value in per_service.items():
                # Outliers over near-zero means (one or two artifacts) are not a layer split.
                dominant = value >= self.minimum and value >= self.dominance * totals[service]
                if spread and value > limit and dominant:
                    findings.append(
                        _candidate(
                            RuleId.WRONG_CUTS,
                            next(s.root for s in model.services if s.name == service),
                            f"Wrong cut candidate: {service} holds {value} {layer}-layer artifacts (mean {mean:.1f}, limit {limit:.1f}).",
                            f"Rule after {MSANOSE}: an artifact count above the mean plus two sample standard deviations across services. MAZE also requires at least {self.minimum} artifacts, with that layer holding {self.dominance:.0%} or more of the service's artifacts.",
                        )
                    )
        return ValidationResult(
            validator_name=self.name, check_id=self.check_id, violations=tuple(findings)
        )


class ServiceIntimacyValidator(InfraAnalysisValidator):
    """MSANose §5.6: a service with its own database that also uses another service's database."""

    check_id = LogicalCheckId.SERVICE_INTIMACY
    specificity_name = "Inappropriate service intimacy"
    description = "Review services that use another service's database besides their own."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        users: dict[str, set[str]] = defaultdict(set)
        for reference in model.databases.references:
            users[reference.identity].add(reference.service)
        by_service: dict[str, set[str]] = defaultdict(set)
        for identity, services in users.items():
            for service in services:
                by_service[service].add(identity)
        findings = []
        for service, databases in sorted(by_service.items()):
            private = sorted(d for d in databases if users[d] == {service})
            shared = sorted(d for d in databases if len(users[d]) > 1)
            for database in shared if private else ():
                others = ", ".join(sorted(users[database] - {service}))
                findings.append(
                    _candidate(
                        RuleId.SERVICE_INTIMACY,
                        service,
                        f"Inappropriate service intimacy candidate: {service} uses {database}, shared with {others}, besides its own {', '.join(private)}.",
                        f"Rule after {MSANOSE}: a duplicate datasource in a service that also has a private datasource. The entity-overlap variant is not assessed.",
                    )
                )
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=tuple(findings),
            coverage=model.databases.coverage,
        )


# Configuration-management libraries; MARS checks for "existing service configuration libraries".
_CONFIG_LIBRARIES = (
    "org.springframework.cloud:spring-cloud-starter-config",
    "org.springframework.cloud:spring-cloud-config-",
    "org.springframework.cloud:spring-cloud-starter-consul-config",
    "org.springframework.cloud:spring-cloud-starter-zookeeper-config",
    "org.springframework.cloud:spring-cloud-starter-kubernetes",
    "org.springframework.cloud:spring-cloud-starter-vault-config",
    "com.alibaba.cloud:spring-cloud-starter-alibaba-nacos-config",
    "com.ctrip.framework.apollo:apollo-client",
    "com.netflix.archaius:",
    "io.quarkus:quarkus-spring-cloud-config-client",
    "io.quarkus:quarkus-kubernetes-config",
    "io.quarkiverse.config:quarkus-config-consul",
)


_WORKLOADS = {"Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob"}


def _configmap_services(model: ApplicationModel) -> set[str]:
    """Services whose Kubernetes workload takes environment or files from a ConfigMap."""
    names = {service.name for service in model.services}
    fed: set[str] = set()
    for file, text in model.source_files.items():
        if not file.endswith((".yml", ".yaml")) or "configMap" not in text:
            continue
        try:
            documents = list(yaml.safe_load_all(text))
        except yaml.YAMLError:
            continue  # templated manifests (Helm) are not parsed
        for document in documents:
            if not isinstance(document, dict) or document.get("kind") not in _WORKLOADS:
                continue
            metadata = document.get("metadata")
            metadata = metadata if isinstance(metadata, dict) else {}
            labels = metadata.get("labels")
            labels = labels if isinstance(labels, dict) else {}
            candidates = {
                str(value)
                for value in (
                    metadata.get("name"),
                    labels.get("app"),
                    labels.get("app.kubernetes.io/name"),
                )
                if value
            } & names
            if candidates and re.search(
                r"configMap(?:Ref|KeyRef)?\b", yaml.safe_dump(document.get("spec") or {})
            ):
                fed.update(candidates)
    return fed


class ManualConfigurationValidator(InfraAnalysisValidator):
    """MARS: a configured service without any configuration-management library."""

    check_id = LogicalCheckId.MANUAL_CONFIGURATION
    specificity_name = "Manual configuration"
    description = "Review services configured only through their own files."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        dependencies, missing = _service_dependencies(model)
        coverage = (
            [
                _gap(
                    f"Maven dependencies are unavailable for {', '.join(missing)}; configuration libraries are not checked there."
                )
            ]
            if missing
            else []
        )
        managed = _configmap_services(model)
        findings = [
            _candidate(
                RuleId.MANUAL_CONFIGURATION,
                service.root,
                f"Manual configuration candidate: {service.name} has configuration but no configuration-management dependency.",
                f"Rule after {MARS}: configuration present and none of the recognized configuration libraries declared. A Kubernetes workload fed from a ConfigMap also counts as managed configuration.",
            )
            for service in model.services
            if service.name in dependencies
            and service.name not in managed
            and model.configuration.get(service.root)
            and not any(c.startswith(_CONFIG_LIBRARIES) for c in dependencies[service.name])
        ]
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=tuple(findings),
            coverage=tuple(coverage),
        )


class MultipleInstancesPerHostValidator(InfraAnalysisValidator):
    """MARS: no Compose deployment and no service has its own Dockerfile."""

    check_id = LogicalCheckId.MULTIPLE_INSTANCES_PER_HOST
    specificity_name = "Multiple instances per host"
    description = "Review applications without per-service container or orchestration declarations."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        if len(model.services) < 2:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="Multiple instances per host needs at least two services.",
            )
        names = {PurePosixPath(file).name for file in model.source_files}
        compose = bool(names & COMPOSE_NAMES)
        # Kubernetes workloads are also a per-service deployment technology (not in the MARS rule).
        kubernetes = any(
            PurePosixPath(file).suffix in {".yml", ".yaml"}
            and re.search(r"(?m)^kind:\s*(?:Deployment|StatefulSet|DaemonSet)\s*$", text)
            for file, text in model.source_files.items()
        )
        containerized = {
            owner(file, model.services)
            for file in model.source_files
            if PurePosixPath(file).name.startswith(("Dockerfile", "Containerfile"))
        }
        if compose or kubernetes or containerized & {s.name for s in model.services}:
            return ValidationResult(validator_name=self.name, check_id=self.check_id)
        finding = _candidate(
            RuleId.MULTIPLE_INSTANCES_PER_HOST,
            ".",
            f"Multiple instances per host candidate: none of {len(model.services)} services has a Dockerfile, and no Compose or Kubernetes workload is declared.",
            f"Rule after {MARS}: no Compose file and no per-service Dockerfile; MAZE also accepts Kubernetes workloads.",
        )
        return ValidationResult(
            validator_name=self.name, check_id=self.check_id, violations=(finding,)
        )


def _per_service(
    rule: RuleId,
    model: ApplicationModel,
    flagged: dict[str, tuple[str, ...]],
    checked: int,
    issue: str,
    rule_text: str,
) -> list[Violation]:
    """One candidate per flagged service, or one application candidate when all checked are flagged."""
    if len(flagged) > 1 and len(flagged) == checked:
        names = ", ".join(sorted(flagged))
        return [
            _candidate(
                rule,
                ".",
                f"{issue.format(service=f'all {len(flagged)} checked services', declares='declare', is_='are')} Services: {names}.",
                rule_text,
                *(detail for details in flagged.values() for detail in details),
            )
        ]
    roots = {service.name: service.root for service in model.services}
    return [
        _candidate(
            rule,
            roots[name],
            issue.format(service=name, declares="declares", is_="is"),
            rule_text,
            *details,
        )
        for name, details in sorted(flagged.items())
    ]


def _missing_maven(missing: list[str], subject: str) -> list[CoverageIssue]:
    return (
        [
            _gap(
                f"Maven dependencies are unavailable for {', '.join(missing)}; {subject} is not checked there."
            )
        ]
        if missing
        else []
    )


# Health-check libraries. MARS's list also counts Hystrix, Ribbon, Turbine and Istio clients;
# those are resilience or routing libraries and are not counted here.
_HEALTH_LIBRARIES = (
    "org.springframework.boot:spring-boot-starter-actuator",
    "org.springframework.boot:spring-boot-actuator",
    "io.quarkus:quarkus-smallrye-health",
    "org.eclipse.microprofile.health:",
    "io.micronaut:micronaut-management",
    "io.helidon.health:",
    # Spring Cloud servers that depend on spring-boot-starter-actuator in compile scope
    # (config-server 1.2/2.2, netflix-eureka-server 1.2/2.0/2.2, starter-netflix-zuul 2.2).
    "org.springframework.cloud:spring-cloud-config-server",
    "org.springframework.cloud:spring-cloud-starter-config-server",
    "org.springframework.cloud:spring-cloud-netflix-eureka-server",
    "org.springframework.cloud:spring-cloud-starter-netflix-eureka-server",
    "org.springframework.cloud:spring-cloud-starter-eureka-server",
    "org.springframework.cloud:spring-cloud-starter-netflix-zuul",
    "org.springframework.cloud:spring-cloud-starter-zuul",  # 1.2.5 pulls actuator and hystrix
)


class NoHealthCheckValidator(InfraAnalysisValidator):
    """MARS: a service with no health-check library and no declared container health check."""

    check_id = LogicalCheckId.NO_HEALTH_CHECK
    specificity_name = "No health check"
    description = "Review services without a health endpoint library or container health check."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        if not model.services:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="No application services were discovered.",
            )
        dependencies, _ = _service_dependencies(model)
        states: dict[str, set[HealthState]] = defaultdict(set)
        for deployment in model.health.deployments:
            states[deployment.service].update(check.state for check in deployment.checks)
        flagged: dict[str, tuple[str, ...]] = {}
        coverage: list[CoverageIssue] = []
        for service in model.services:
            if HealthState.DECLARED in states[service.name] or any(
                c.startswith(_HEALTH_LIBRARIES) for c in dependencies.get(service.name, ())
            ):
                continue
            if service.name not in dependencies:
                coverage.append(
                    _gap(
                        f"Maven dependencies are unavailable for {service.name}; health-check libraries are not checked there."
                    )
                )
            elif HealthState.UNKNOWN in states[service.name]:
                coverage.append(
                    _gap(
                        f"{service.name}: container health declaration is unresolved and no health-check library is declared."
                    )
                )
            else:
                flagged[service.name] = ()
        findings = _per_service(
            RuleId.NO_HEALTH_CHECK,
            model,
            flagged,
            len(model.services) - len(coverage),
            "No health check candidate: {service} {declares} no health-check library and no container health check.",
            f"Rule after {MARS}: none of the recognized health-check libraries ({', '.join(_HEALTH_LIBRARIES)}) and no declared Compose healthcheck or Kubernetes probe.",
        )
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=tuple(findings),
            coverage=tuple(coverage),
        )


# Distributed-logging libraries (appenders that ship logs off the host). MARS's list also holds
# Guava, Zipkin and Grafana clients, which do not ship logs; those are not counted here.
_LOGGING_LIBRARIES = (
    "net.logstash.logback:logstash-logback-encoder",
    "net.logstash.log4j:",
    "org.fluentd:",
    "org.komamitsu:fluency",
    "com.github.loki4j:",
    "de.siegmar:logback-gelf",
    "biz.paluch.logging:logstash-gelf",
    "io.quarkus:quarkus-logging-gelf",
    "co.elastic.logging:",
    "com.splunk.logging:",
    "io.opentelemetry.instrumentation:opentelemetry-logback-appender",
    "io.opentelemetry.instrumentation:opentelemetry-log4j-appender",
)
# Log shippers and drivers declared in deployment files collect container output for all services.
_LOG_SHIPPER = re.compile(
    r"(?im)^\s*(?:-\s*)?image:\s*[\"']?[\w./:-]*?(?<![a-z0-9])(?:logstash|fluentd|fluent-bit|filebeat|promtail|graylog|vector)(?![a-z0-9])"
    r"|^\s*driver:\s*[\"']?(?:fluentd|gelf|syslog|splunk|awslogs|gcplogs|loki)\b"
)


def _shippers(model: ApplicationModel) -> list[str]:
    return [
        f"{file}:{text.count(chr(10), 0, match.start()) + 1}"
        for file, text in sorted(model.source_files.items())
        if file.endswith((".yml", ".yaml")) and "/test/" not in f"/{file}"
        for match in _LOG_SHIPPER.finditer(text)
    ]


_OTEL_LOGS = re.compile(r"(?m)^\s*quarkus\.otel\.logs\.enabled\s*[=:]\s*true\s*$")


def _otel_logs(name: str, text: str) -> bool:
    if name.endswith(".properties"):
        return bool(_OTEL_LOGS.search(text))
    # YAML nests the key (quarkus: otel: logs: enabled: true).
    return any(
        path.endswith("quarkus.otel.logs.enabled") and line.split(":", 1)[-1].strip() == "true"
        for path, line in zip(_key_paths(text), text.splitlines(), strict=True)
    )


def _shipping_services(model: ApplicationModel) -> set[str]:
    """Services that ship their own logs: a Filebeat config or OpenTelemetry log export."""
    shipping = set()
    for file, text in model.source_files.items():
        name = PurePosixPath(file).name
        if name in {"filebeat.yml", "filebeat.yaml"} or (
            _CONFIG_NAME.fullmatch(name) and _otel_logs(name, text)
        ):
            if (service := owner(file, model.services)) is not None:
                shipping.add(service)
    return shipping


class LocalLoggingValidator(InfraAnalysisValidator):
    """MARS: no distributed-logging library in a service and no shared log collection."""

    check_id = LogicalCheckId.LOCAL_LOGGING
    specificity_name = "Local logging"
    description = "Review services whose logs are not shipped to a shared collector."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        if not model.services:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="No application services were discovered.",
            )
        shippers = _shippers(model)
        if shippers:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                notes=tuple(
                    f"Shared log collection declared at {s}; runtime collection is unverified."
                    for s in shippers
                ),
            )
        dependencies, missing = _service_dependencies(model)
        log_files: dict[str, list[str]] = defaultdict(list)
        for declaration in model.observability.declarations:
            if declaration.kind is ObservabilityKind.LOG_FILE:
                log_files[declaration.service].append(
                    f"Local log file declared at {declaration.file}:{declaration.line}."
                )
        shipping = _shipping_services(model)
        flagged = {
            name: tuple(log_files[name])
            for name, coordinates in dependencies.items()
            if name not in shipping
            and not any(c.startswith(_LOGGING_LIBRARIES) for c in coordinates)
        }
        findings = _per_service(
            RuleId.LOCAL_LOGGING,
            model,
            flagged,
            len(dependencies),
            "Local logging candidate: {service} {declares} no distributed-logging library, and no log shipper or logging driver is declared.",
            f"Rule after {MARS}: none of the recognized log-shipping libraries and no Logstash, Fluentd, Fluent Bit, Filebeat, Promtail, Graylog or Vector image or remote Compose logging driver.",
        )
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=tuple(findings),
            coverage=tuple(_missing_maven(missing, "log shipping")),
        )


# Metrics and tracing libraries. Spring Boot Actuator alone is a health library (MARS counts it
# there), so it does not count as monitoring.
_MONITORING_LIBRARIES = (
    "io.micrometer:micrometer-registry-",
    "io.micrometer:micrometer-tracing",
    "io.prometheus:",
    "io.zipkin",
    "org.springframework.cloud:spring-cloud-starter-sleuth",
    "org.springframework.cloud:spring-cloud-starter-zipkin",
    "org.springframework.cloud:spring-cloud-sleuth-zipkin",
    "io.opentelemetry",
    "io.jaegertracing:",
    "org.apache.skywalking:",
    "co.elastic.apm:",
    "io.dropwizard.metrics:",
    "com.newrelic.agent.java:",
    "com.datadoghq:",
    "de.codecentric:spring-boot-admin-starter-client",
    "io.quarkus:quarkus-micrometer",
    "io.quarkus:quarkus-smallrye-metrics",
    "io.quarkus:quarkus-opentelemetry",
    "io.quarkus:quarkus-smallrye-opentracing",
    "org.springframework.cloud:spring-cloud-starter-netflix-hystrix-dashboard",
    "org.springframework.cloud:spring-cloud-starter-hystrix-dashboard",
    "org.springframework.cloud:spring-cloud-starter-netflix-turbine",
    "org.springframework.cloud:spring-cloud-starter-turbine",
    "org.springframework.cloud:spring-cloud-netflix-turbine",
    "org.springframework.cloud:spring-cloud-netflix-hystrix-dashboard",
    "de.codecentric:spring-boot-admin-starter-server",
    "de.codecentric:spring-boot-admin-server",
)
# Hystrix publishes metrics streams; they count as monitoring once Turbine or a dashboard collects them.
_HYSTRIX = (
    "org.springframework.cloud:spring-cloud-starter-netflix-hystrix",
    "org.springframework.cloud:spring-cloud-starter-hystrix",
    # The Zuul starter depends on the Hystrix starter in compile scope.
    "org.springframework.cloud:spring-cloud-starter-netflix-zuul",
    "org.springframework.cloud:spring-cloud-starter-zuul",  # 1.2.5 pulls actuator and hystrix
)
_AGGREGATORS = (
    "org.springframework.cloud:spring-cloud-starter-netflix-hystrix-dashboard",
    "org.springframework.cloud:spring-cloud-starter-hystrix-dashboard",
    "org.springframework.cloud:spring-cloud-starter-netflix-turbine",
    "org.springframework.cloud:spring-cloud-starter-turbine",
    "org.springframework.cloud:spring-cloud-netflix-turbine",
    "org.springframework.cloud:spring-cloud-netflix-hystrix-dashboard",
)


class InsufficientMonitoringValidator(InfraAnalysisValidator):
    """MARS: a service with no monitoring library and no scrape declaration."""

    check_id = LogicalCheckId.INSUFFICIENT_MONITORING
    specificity_name = "Insufficient monitoring"
    description = "Review services without a metrics or tracing library or scrape target."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        if not model.services:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="No application services were discovered.",
            )
        dependencies, missing = _service_dependencies(model)
        scraped = {
            d.service
            for d in model.observability.declarations
            if d.kind is ObservabilityKind.PROMETHEUS
        }
        aggregated = any(
            c.startswith(_AGGREGATORS) for coordinates in dependencies.values() for c in coordinates
        )
        libraries = _MONITORING_LIBRARIES + (_HYSTRIX if aggregated else ())
        flagged: dict[str, tuple[str, ...]] = {
            name: ()
            for name, coordinates in dependencies.items()
            if name not in scraped and not any(c.startswith(libraries) for c in coordinates)
        }
        findings = _per_service(
            RuleId.INSUFFICIENT_MONITORING,
            model,
            flagged,
            len(dependencies),
            "Insufficient monitoring candidate: {service} {declares} no metrics or tracing library and {is_} missing from the declared scrape targets.",
            f"Rule after {MARS}: none of the recognized monitoring libraries (Micrometer registries, Prometheus, Zipkin, Sleuth, OpenTelemetry and others) and no Prometheus static scrape of the service.",
        )
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=tuple(findings),
            coverage=tuple(_missing_maven(missing, "monitoring")),
        )


_CIRCUIT_BREAKERS = (
    "io.github.resilience4j:",
    "org.springframework.cloud:spring-cloud-starter-circuitbreaker",
    "org.springframework.cloud:spring-cloud-starter-netflix-hystrix",
    "org.springframework.cloud:spring-cloud-starter-hystrix",
    "com.netflix.hystrix:",
    "com.alibaba.csp:sentinel",
    "com.alibaba.cloud:spring-cloud-starter-alibaba-sentinel",
    "io.quarkus:quarkus-smallrye-fault-tolerance",
    "dev.failsafe:",
    "net.jodah:failsafe",
)
_BREAKER_ANNOTATION = re.compile(r"@(?:CircuitBreaker|HystrixCommand|SentinelResource)\b")
# A literal number passed to a timeout setter or builder, e.g. setReadTimeout(5000),
# .connectTimeout(Duration.ofSeconds(5)) or MicroProfile @Timeout(500).
_CODE_TIMEOUT = re.compile(
    r"(?i)\b(?:set)?(?:connect(?:ion)?|read|write|socket|response|call|connectionrequest|request)?"
    r"timeout(?:millis|seconds|ms)?\s*\(\s*(?:java\.time\.)?(?:duration\.of\w+\(\s*)?\d"
)
# A literal timeout setting in application configuration, e.g. `connectTimeout: 5000`.
_CONFIG_TIMEOUT = re.compile(
    r"(?i)^\s*[\w.\[\]-]*timeout[\w.\[\]-]*\s*[:=]\s*[\"']?\d+(?:\.\d+)?\s*(?:ms|s|m|h)?[\"']?\s*(?:#.*)?$"
)
_CONFIG_NAME = re.compile(r"(?:application|bootstrap)[\w-]*\.(?:ya?ml|properties)$")


_BREAKER_KEY = re.compile(r"(?i)hystrix|resilience4j|circuit-?breaker")


def _key_paths(text: str) -> list[str]:
    """Dotted key path per line, following YAML indentation; properties keys are already dotted."""
    stack: list[tuple[int, str]] = []
    paths = []
    for line in text.splitlines():
        match = re.match(r"^(\s*)(?:-\s+)?([\w.\[\]-]+)\s*[:=]", line)
        if not match or line.lstrip().startswith("#"):
            paths.append(".".join(key for _, key in stack))
            continue
        indent = len(match[1])
        while stack and stack[-1][0] >= indent:
            stack.pop()
        stack.append((indent, match[2]))
        paths.append(".".join(key for _, key in stack))
    return paths


def _timeout_sites(text: str, pattern: re.Pattern[str], config: bool = False) -> list[int]:
    # Circuit-breaker settings (e.g. hystrix...timeoutInMilliseconds) are protection, not the smell.
    paths = _key_paths(text) if config else []
    return [
        number
        for number, line in enumerate(text.splitlines(), 1)
        if not line.lstrip().startswith(("//", "*", "#"))
        and pattern.search(line)
        and not (config and _BREAKER_KEY.search(paths[number - 1]))
    ]


class TimeoutsValidator(InfraAnalysisValidator):
    """MARS: hard-coded timeout values in a service that has no circuit breaker."""

    check_id = LogicalCheckId.TIMEOUTS
    specificity_name = "Timeouts"
    description = "Review fixed timeout values in services without a circuit breaker."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        if not model.services:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="No application services were discovered.",
            )
        dependencies, missing = _service_dependencies(model)
        sites: dict[str, list[str]] = defaultdict(list)
        annotated: set[str] = set()
        for file, text in sorted(model.source_files.items()):
            holder = owner(file, model.services)
            if holder is None or "/test/" in f"/{file}":
                continue
            name = PurePosixPath(file).name
            if name.endswith((".java", ".kt")):
                if _BREAKER_ANNOTATION.search(text):
                    annotated.add(holder)
                lines = _timeout_sites(text, _CODE_TIMEOUT)
            elif _CONFIG_NAME.fullmatch(name):
                lines = _timeout_sites(text, _CONFIG_TIMEOUT, config=True)
            else:
                continue
            sites[holder].extend(f"{file}:{line}" for line in lines)
        findings = []
        for service in model.services:
            found = sites.get(service.name)
            if (
                not found
                or service.name not in dependencies
                or service.name in annotated
                or any(c.startswith(_CIRCUIT_BREAKERS) for c in dependencies[service.name])
            ):
                continue
            file, line = found[0].rsplit(":", 1)
            findings.append(
                replace(
                    _candidate(
                        RuleId.TIMEOUTS,
                        file,
                        f"Timeouts candidate: {service.name} fixes {len(found)} timeout value(s) and declares no circuit breaker.",
                        f"Rule after {MARS}: a literal timeout in source or application configuration, and no recognized circuit-breaker library or annotation. Retry libraries are not counted as breakers.",
                        *(f"Timeout value at {site}." for site in found),
                    ),
                    line_number=int(line),
                )
            )
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=tuple(findings),
            coverage=tuple(
                _missing_maven([m for m in missing if m in sites], "circuit-breaker presence")
            ),
            notes=(
                "A fixed timeout is a review prompt, not a defect: check that the value is tuned and that a circuit breaker or fallback bounds repeated failures.",
            ),
        )


class MicroserviceGreedyValidator(InfraAnalysisValidator):
    """MSANose §5.11: a service whose artifact counts are an outlier below mean - 2σ."""

    check_id = LogicalCheckId.MICROSERVICE_GREEDY
    specificity_name = "Microservice greedy"
    description = (
        "Review services that are undersized outliers in front-end, service or entity artifacts."
    )

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        if len(model.services) < 3:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="Greedy outliers need at least three services.",
            )
        findings = []
        notes = []
        for layer, per_service in _layer_counts(model).items():
            values = list(per_service.values())
            mean, spread = statistics.mean(values), statistics.stdev(values)
            limit = mean - 2 * spread
            notes.append(f"{layer}: mean {mean:.1f}, lower limit {limit:.1f}.")
            for service, value in per_service.items():
                if spread and value < limit:
                    findings.append(
                        _candidate(
                            RuleId.MICROSERVICE_GREEDY,
                            next(s.root for s in model.services if s.name == service),
                            f"Microservice greedy candidate: {service} holds {value} {layer}-layer artifacts (mean {mean:.1f}, lower limit {limit:.1f}).",
                            f"Rule after {MSANOSE}: an artifact count below the mean minus two sample standard deviations across services. Counts cannot go below zero, so this fires only when the other services are large and uniform.",
                        )
                    )
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=tuple(findings),
            notes=tuple(notes),
        )
