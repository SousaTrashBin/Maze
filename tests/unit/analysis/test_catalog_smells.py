"""Supporting candidates for MSANose/MARS catalog smells follow the papers' rules."""

import unittest
from pathlib import Path

from orchestrator.core.application import MavenModule
from orchestrator.core.communication.topology import ServiceCall
from orchestrator.core.discovery.declarations import (
    DeclarationFact,
    DeclarationKind,
    DeclarationWitness,
)
from orchestrator.core.discovery.inventory import BuildModule, ModuleRole
from orchestrator.core.discovery.maven import MavenDependency
from orchestrator.core.discovery.services import Service
from orchestrator.core.persistence.databases import DatabaseExtraction, DatabaseReference
from orchestrator.core.results import AnalysisStatus
from orchestrator.logical_analysis.infrastructure.catalog_smells import (
    EsbUsageValidator,
    ManualConfigurationValidator,
    MultipleInstancesPerHostValidator,
    ServiceIntimacyValidator,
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
