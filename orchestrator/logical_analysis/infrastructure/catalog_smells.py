"""Supporting review candidates for catalog smells detected by MSANose and MARS.

Each rule follows the cited paper; thresholds are stated in the finding. Candidates ask for
review and never establish an architectural defect on their own.
"""

import math
import re
import statistics
from collections import defaultdict
from pathlib import PurePosixPath

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.application import ApplicationModel
from orchestrator.core.communication.topology import call_graph
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.compose import COMPOSE_NAMES
from orchestrator.core.discovery.declarations import DeclarationKind
from orchestrator.core.discovery.inventory import ModuleRole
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


class WrongCutsValidator(InfraAnalysisValidator):
    """MSANose §5.3: a service whose layer artifacts are an outlier above mean + 2σ."""

    check_id = LogicalCheckId.WRONG_CUTS
    specificity_name = "Wrong cuts"
    description = "Review services whose artifacts concentrate in one technical layer."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        names = [service.name for service in model.services]
        if len(names) < 3:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="Wrong-cut outliers need at least three services.",
            )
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
        findings = []
        for layer, per_service in counts.items():
            values = list(per_service.values())
            mean, spread = statistics.mean(values), statistics.stdev(values)
            limit = mean + 2 * spread
            for service, value in per_service.items():
                if spread and value > limit:
                    findings.append(
                        _candidate(
                            RuleId.WRONG_CUTS,
                            next(s.root for s in model.services if s.name == service),
                            f"Wrong cut candidate: {service} holds {value} {layer}-layer artifacts (mean {mean:.1f}, limit {limit:.1f}).",
                            f"Rule after {MSANOSE}: an artifact count above the mean plus two sample standard deviations across services.",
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
        findings = [
            _candidate(
                RuleId.MANUAL_CONFIGURATION,
                service.root,
                f"Manual configuration candidate: {service.name} has configuration but no configuration-management dependency.",
                f"Rule after {MARS}: configuration present and none of the recognized configuration libraries declared.",
            )
            for service in model.services
            if service.name in dependencies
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
        if not model.services:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="No application services were discovered.",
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
