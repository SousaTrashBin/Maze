"""Supporting candidates for MSANose/MARS catalog smells follow the papers' rules."""

import unittest
from dataclasses import replace
from pathlib import Path

from orchestrator.core.application import MavenModule
from orchestrator.core.communication.topology import ServiceCall
from orchestrator.core.discovery.declarations import (
    DeclarationFact,
    DeclarationKind,
    DeclarationWitness,
)
from orchestrator.core.discovery.health import (
    HealthCheck,
    HealthDeployment,
    HealthInventory,
    HealthState,
)
from orchestrator.core.discovery.inventory import BuildModule, ModuleRole
from orchestrator.core.discovery.maven import MavenDependency
from orchestrator.core.discovery.observability import (
    ObservabilityDeclaration,
    ObservabilityInventory,
    ObservabilityKind,
)
from orchestrator.core.discovery.services import Service
from orchestrator.core.persistence.databases import DatabaseExtraction, DatabaseReference
from orchestrator.core.results import AnalysisStatus
from orchestrator.logical_analysis.infrastructure.catalog_smells import (
    EsbUsageValidator,
    InsufficientMonitoringValidator,
    LocalLoggingValidator,
    ManualConfigurationValidator,
    MicroserviceGreedyValidator,
    MultipleInstancesPerHostValidator,
    NoHealthCheckValidator,
    ServiceIntimacyValidator,
    TimeoutsValidator,
    TooManyStandardsValidator,
    WrongCutsValidator,
)
from tests.support.models import application_model


def services(*names: str) -> tuple[Service, ...]:
    return tuple(Service(name, name) for name in names)


def call(source: str, destination: str) -> ServiceCall:
    return ServiceCall(source, destination, Path(f"{source}/C.java"), 1, "http")


def module(service: str, *coordinates: str) -> MavenModule:
    dependencies = tuple(MavenDependency(*c.split(":")) for c in coordinates)
    return MavenModule(service, "acme", service, "jar", dependencies, ())


class CatalogSmellTests(unittest.IsolatedAsyncioTestCase):
    async def test_esb_needs_balanced_links_to_nearly_all_services(self):
        names = ("bus", "a", "b", "c", "d")
        hub = [call(n, "bus") for n in "abcd"] + [call("bus", n) for n in "abcd"]
        result = await EsbUsageValidator().validate(
            application_model(services=services(*names), calls=tuple(hub))
        )
        self.assertEqual([v.file for v in result.violations], ["bus"])
        # A pure provider called by everyone is not a bus: no outgoing calls.
        provider = [call(n, "bus") for n in "abcd"]
        result = await EsbUsageValidator().validate(
            application_model(services=services(*names), calls=tuple(provider))
        )
        self.assertFalse(result.violations)
        small = await EsbUsageValidator().validate(application_model(services=services("a", "b")))
        self.assertIs(small.status, AnalysisStatus.SKIPPED)

    async def test_too_many_standards_counts_layers_and_reports_missing_maven_data(self):
        model = application_model(
            services=services("a", "b", "c", "d"),
            modules=(
                module("a", "org.springframework.boot:spring-boot-starter-data-jpa"),
                module("b", "org.springframework.boot:spring-boot-starter-data-mongodb"),
                module("c", "org.springframework.boot:spring-boot-starter-data-redis"),
            ),
            application_inventory=tuple(
                BuildModule(n, "maven", ModuleRole.APPLICATION, framework="spring") for n in "abc"
            ),
        )
        result = await TooManyStandardsValidator().validate(model)
        self.assertEqual(len(result.violations), 1)
        self.assertIn("data layer uses 3 standards", result.violations[0].issue)
        self.assertTrue(any("unavailable for d" in gap.detail for gap in result.coverage))

    async def test_wrong_cuts_flag_layer_outliers_and_ignore_tests(self):
        names = tuple("abcdefg")
        files = {f"{n}/src/main/java/{n}/S.java": "@Service\nclass S {}" for n in names}
        files.update(
            {f"a/src/main/java/a/E{i}.java": "@Entity\nclass E {}" for i in range(12)}
            | {"b/src/test/java/b/E.java": "@Entity\nclass E {}"}
        )
        result = await WrongCutsValidator().validate(
            application_model(services=services(*names), source_files=files)
        )
        self.assertEqual([v.file for v in result.violations], ["a"])
        self.assertIn("12 data-layer artifacts", result.violations[0].issue)
        # A gateway serving the front end's pages is not a presentation-layer wrong cut.
        pages = {f"g/src/main/resources/static/p{i}.html": "<html/>" for i in range(12)}
        gateway = DeclarationFact(
            DeclarationKind.GATEWAY,
            (DeclarationWitness("g/src/main/java/G.java", 3, "zuul-gateway"),),
        )
        for declarations, expected in (((), ["g"]), ((gateway,), [])):
            result = await WrongCutsValidator().validate(
                application_model(
                    services=services(*names, "g"),
                    source_files={
                        **pages,
                        **{f"{n}/S.java": "@Service\nclass S {}" for n in names},
                    },
                    declarations=declarations,
                )
            )
            self.assertEqual([v.file for v in result.violations], expected)

    async def test_intimacy_needs_a_private_database_besides_the_shared_one(self):
        references = (
            DatabaseReference("orders", "postgres://db/orders", ()),
            DatabaseReference("orders", "postgres://db/payments", ()),
            DatabaseReference("payments", "postgres://db/payments", ()),
        )
        result = await ServiceIntimacyValidator().validate(
            application_model(databases=DatabaseExtraction(references, ()))
        )
        self.assertEqual([v.file for v in result.violations], ["orders"])
        shared_only = references[1:]
        result = await ServiceIntimacyValidator().validate(
            application_model(databases=DatabaseExtraction(shared_only, ()))
        )
        self.assertFalse(result.violations)

    async def test_manual_configuration_respects_config_libraries(self):
        model = application_model(
            services=services("a", "b"),
            modules=(
                module("a", "org.springframework.cloud:spring-cloud-starter-config"),
                module("b", "org.springframework.boot:spring-boot-starter-web"),
            ),
            configuration={"a": {"server.port": "8080"}, "b": {"server.port": "8081"}},
        )
        result = await ManualConfigurationValidator().validate(model)
        self.assertEqual([v.file for v in result.violations], ["b"])

    async def test_multiple_instances_per_host_needs_no_compose_kubernetes_or_dockerfile(self):
        bare = application_model(
            services=services("a", "b"), source_files={"a/App.java": "", "b/App.java": ""}
        )
        self.assertEqual(
            len((await MultipleInstancesPerHostValidator().validate(bare)).violations), 1
        )
        for extra in (
            {"docker-compose.yml": "services: {}"},
            {"a/Dockerfile": "FROM eclipse-temurin"},
            {"k8s/a.yaml": "apiVersion: apps/v1\nkind: Deployment\n"},
        ):
            with self.subTest(extra=extra):
                model = application_model(
                    services=services("a", "b"),
                    source_files={"a/App.java": "", "b/App.java": "", **extra},
                )
                result = await MultipleInstancesPerHostValidator().validate(model)
                self.assertFalse(result.violations)

    async def test_no_health_check_accepts_libraries_or_declared_container_checks(self):
        def health(state: HealthState) -> HealthInventory:
            return HealthInventory((HealthDeployment("b", "compose:b", (HealthCheck(state),)),))

        base = application_model(
            services=services("a", "b", "c"),
            modules=(
                module("a", "org.springframework.boot:spring-boot-starter-actuator"),
                module("b", "org.springframework.boot:spring-boot-starter-web"),
            ),
        )
        result = await NoHealthCheckValidator().validate(base)
        self.assertEqual([v.file for v in result.violations], ["b"])
        self.assertTrue(any("unavailable for c" in gap.detail for gap in result.coverage))
        declared = await NoHealthCheckValidator().validate(
            replace(base, health=health(HealthState.DECLARED))
        )
        self.assertFalse(declared.violations)
        unknown = await NoHealthCheckValidator().validate(
            replace(base, health=health(HealthState.UNKNOWN))
        )
        self.assertFalse(unknown.violations)
        self.assertTrue(any("b: container health" in gap.detail for gap in unknown.coverage))

    async def test_local_logging_is_cleared_by_a_shipper_and_aggregates_all_services(self):
        log_file = ObservabilityDeclaration(
            ObservabilityKind.LOG_FILE, "a", "a/application.yml", 3, "logging.file"
        )
        model = application_model(
            services=services("a", "b"),
            modules=(
                module("a", "org.springframework.boot:spring-boot-starter-web"),
                module("b", "org.springframework.boot:spring-boot-starter-web"),
            ),
            observability=ObservabilityInventory((log_file,)),
        )
        result = await LocalLoggingValidator().validate(model)
        self.assertEqual([v.file for v in result.violations], ["."])
        self.assertIn("all 2 checked services", result.violations[0].issue)
        self.assertIn("a/application.yml:3", " ".join(result.violations[0].details))
        shipped = replace(
            model,
            modules=(
                module("a", "net.logstash.logback:logstash-logback-encoder"),
                model.modules[1],
            ),
        )
        self.assertEqual(
            [v.file for v in (await LocalLoggingValidator().validate(shipped)).violations], ["b"]
        )
        for file, text in (
            ("docker-compose.yml", "services:\n  logs:\n    image: fluent/fluent-bit:2.2\n"),
            ("docker-compose.yml", "services:\n  a:\n    logging:\n      driver: gelf\n"),
            ("k8s/efk.yaml", "        image: example/gcr_io_fluentd-elasticsearch:v2.2.0\n"),
        ):
            with self.subTest(file=file, text=text):
                collected = replace(model, source_files={file: text})
                self.assertFalse((await LocalLoggingValidator().validate(collected)).violations)

    async def test_insufficient_monitoring_accepts_metrics_libraries_and_scrapes(self):
        scrape = ObservabilityDeclaration(
            ObservabilityKind.PROMETHEUS, "c", "prometheus.yml", 5, "c:8080"
        )
        model = application_model(
            services=services("a", "b", "c"),
            modules=(
                module("a", "io.micrometer:micrometer-registry-prometheus"),
                module("b", "org.springframework.boot:spring-boot-starter-actuator"),
                module("c", "org.springframework.boot:spring-boot-starter-web"),
            ),
            observability=ObservabilityInventory((scrape,)),
        )
        result = await InsufficientMonitoringValidator().validate(model)
        self.assertEqual([v.file for v in result.violations], ["b"])

    async def test_timeouts_need_a_literal_value_and_no_circuit_breaker(self):
        files = {
            "a/src/main/java/a/Client.java": "class C {\n  void f() {\n    factory.setReadTimeout(5000);\n  }\n}",
            "a/src/main/resources/application.yml": "feign:\n  client:\n    connectTimeout: 2000\n    readTimeout: ${READ_TIMEOUT}\n",
            "b/src/main/java/b/Client.java": "// setReadTimeout(5000)\nclass C { int timeout = config.timeout(); }",
            "c/src/test/java/c/T.java": "client.setConnectTimeout(100);",
        }
        model = application_model(
            services=services("a", "b", "c"),
            modules=tuple(
                module(n, "org.springframework.boot:spring-boot-starter-web") for n in "abc"
            ),
            source_files=files,
        )
        result = await TimeoutsValidator().validate(model)
        self.assertEqual(len(result.violations), 1)
        finding = result.violations[0]
        self.assertEqual((finding.file, finding.line_number), ("a/src/main/java/a/Client.java", 3))
        self.assertIn("2 timeout value(s)", finding.issue)
        self.assertIn("application.yml:3", " ".join(finding.details))
        for protected in (
            replace(
                model, modules=(module("a", "io.github.resilience4j:resilience4j-spring-boot3"),)
            ),
            replace(
                model,
                source_files={
                    **files,
                    "a/src/main/java/a/S.java": '@CircuitBreaker(name = "x")\nvoid g() {}',
                },
            ),
        ):
            self.assertFalse((await TimeoutsValidator().validate(protected)).violations)

    async def test_greedy_flags_undersized_outliers_only(self):
        names = tuple("abcdefg")
        files = {
            f"{n}/src/main/java/{n}/S{i}.java": "@Service\nclass S {}"
            for n in names[1:]
            for i in range(5)
        }
        result = await MicroserviceGreedyValidator().validate(
            application_model(services=services(*names), source_files=files)
        )
        self.assertEqual([v.file for v in result.violations], ["a"])
        self.assertIn("0 business-layer artifacts", result.violations[0].issue)
        small = await MicroserviceGreedyValidator().validate(
            application_model(services=services("a", "b"))
        )
        self.assertIs(small.status, AnalysisStatus.SKIPPED)

    async def test_wrong_cuts_need_a_dominant_layer_with_enough_artifacts(self):
        names = tuple("abcdefg")
        files = {f"{n}/src/main/java/{n}/S.java": "@Service\nclass S {}" for n in names}
        # Two entities beside one service object: an outlier, but not a layer split.
        files.update({f"a/src/main/java/a/E{i}.java": "@Entity\nclass E {}" for i in range(2)})
        result = await WrongCutsValidator().validate(
            application_model(services=services(*names), source_files=files)
        )
        self.assertFalse(result.violations)

    async def test_spring_cloud_servers_bring_actuator_health(self):
        model = application_model(
            services=services("config", "registry"),
            modules=(
                module("config", "org.springframework.cloud:spring-cloud-config-server"),
                module(
                    "registry",
                    "org.springframework.cloud:spring-cloud-starter-netflix-eureka-server",
                ),
            ),
        )
        self.assertFalse((await NoHealthCheckValidator().validate(model)).violations)

    async def test_monitoring_servers_and_aggregated_hystrix_count_as_monitoring(self):
        modules = (
            module(
                "dashboard",
                "org.springframework.cloud:spring-cloud-starter-netflix-hystrix-dashboard",
            ),
            module("orders", "org.springframework.cloud:spring-cloud-starter-netflix-hystrix"),
            module("plain", "org.springframework.boot:spring-boot-starter-web"),
        )
        model = application_model(
            services=services("dashboard", "orders", "plain"), modules=modules
        )
        result = await InsufficientMonitoringValidator().validate(model)
        self.assertEqual([v.file for v in result.violations], ["plain"])
        without = replace(model, services=services("orders", "plain"), modules=modules[1:])
        result = await InsufficientMonitoringValidator().validate(without)
        self.assertEqual(len(result.violations), 1)
        self.assertEqual(result.violations[0].file, ".")

    async def test_filebeat_and_opentelemetry_logs_count_as_shipping(self):
        model = application_model(
            services=services("a", "b", "c"),
            modules=tuple(
                module(n, "org.springframework.boot:spring-boot-starter-web") for n in "abc"
            ),
            source_files={
                "a/src/main/resources/docker/filebeat.yml": "filebeat.inputs: []\n",
                "b/src/main/resources/application.properties": "quarkus.otel.logs.enabled=true\n",
                "d/src/main/resources/application.yml": "quarkus:\n  otel:\n    logs:\n      enabled: true\n",
            },
        )
        result = await LocalLoggingValidator().validate(model)
        self.assertEqual([v.file for v in result.violations], ["c"])

    async def test_configmap_fed_workloads_are_managed_configuration(self):
        manifest = (
            "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: a\nspec:\n  template:\n"
            "    spec:\n      containers:\n        - name: a\n          envFrom:\n"
            "            - configMapRef:\n                name: a-config\n"
        )
        model = application_model(
            services=services("a", "b"),
            modules=tuple(
                module(n, "org.springframework.boot:spring-boot-starter-web") for n in "ab"
            ),
            configuration={"a": {"x": "1"}, "b": {"x": "1"}},
            source_files={"k8s/a.yml": manifest, "k8s/broken.yml": "{{ .Values }}: ["},
        )
        result = await ManualConfigurationValidator().validate(model)
        self.assertEqual([v.file for v in result.violations], ["b"])

    async def test_circuit_breaker_timeouts_are_not_hard_coded_timeouts(self):
        files = {
            "a/src/main/resources/application.yml": (
                "hystrix:\n  command:\n    default:\n      execution:\n        isolation:\n"
                "          thread:\n            timeoutInMilliseconds: 10000\n"
                "feign:\n  client:\n    connectTimeout: 2000\n"
            ),
        }
        model = application_model(
            services=services("a"),
            modules=(module("a", "org.springframework.boot:spring-boot-starter-web"),),
            source_files=files,
        )
        result = await TimeoutsValidator().validate(model)
        self.assertEqual(len(result.violations), 1)
        self.assertEqual(result.violations[0].line_number, 10)
