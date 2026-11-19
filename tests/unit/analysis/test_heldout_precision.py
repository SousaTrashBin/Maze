"""Regressions for false positives found on the held-out benchmark samples."""

import unittest
from dataclasses import replace

from orchestrator.core.application import MavenModule
from orchestrator.core.communication.http import RestExtraction
from orchestrator.core.discovery.declarations import declaration_facts
from orchestrator.core.discovery.maven import MavenDependency
from orchestrator.core.discovery.services import Service
from orchestrator.core.java.models import JavaClient, JavaController, JavaEndpoint, JavaFacts
from orchestrator.logical_analysis.contracts.api_versioning import ApiVersioningValidator
from orchestrator.logical_analysis.contracts.controller_layering import ControllerLayeringValidator
from orchestrator.logical_analysis.infrastructure.catalog_smells import (
    InsufficientMonitoringValidator,
    MultipleInstancesPerHostValidator,
)
from tests.support.models import application_model


def services(*names: str) -> tuple[Service, ...]:
    return tuple(Service(name, name) for name in names)


def module(service: str, *coordinates: str) -> MavenModule:
    dependencies = tuple(MavenDependency(*c.split(":")) for c in coordinates)
    return MavenModule(service, "acme", service, "jar", dependencies, ())


class HeldOutPrecisionTests(unittest.IsolatedAsyncioTestCase):
    def test_hosted_ci_in_a_subproject_is_a_declaration(self):
        fact = declaration_facts({"ui/.travis.yml": "language: node_js\n"}, (), {}, None)[0]
        self.assertEqual([w.file for w in fact.witnesses], ["ui/.travis.yml"])

    async def test_feign_clients_named_repository_are_not_data_repositories(self):
        controller = JavaController("a", "a/C.java", 1, "C", ("ItemServiceRepository",))
        model = application_model(
            services=services("a"), rest=RestExtraction((), controllers=(controller,))
        )
        self.assertTrue((await ControllerLayeringValidator().validate(model)).violations)
        client = JavaClient("a/ItemServiceRepository.java", 1, (), (), "a.ItemServiceRepository")
        feign = replace(model, java=JavaFacts(clients=(client,)))
        self.assertFalse((await ControllerLayeringValidator().validate(feign)).violations)

    async def test_method_less_mappings_report_once_and_fallbacks_are_skipped(self):
        endpoints = tuple(
            JavaEndpoint("a", "a/R.java", 3, ("/items",), False, False, methods=(verb,))
            for verb in ("GET", "POST", "PUT")
        ) + (JavaEndpoint("a", "a/F.java", 5, ("/userServiceFallBack",), False, False),)
        result = await ApiVersioningValidator().validate(
            application_model(services=services("a"), provider_endpoints=endpoints)
        )
        self.assertEqual([(v.file, v.line_number) for v in result.violations], [("a/R.java", 3)])

    async def test_non_starter_turbine_counts_as_monitoring(self):
        model = application_model(
            services=services("turbine"),
            modules=(
                module("turbine", "org.springframework.cloud:spring-cloud-netflix-turbine-amqp"),
            ),
        )
        self.assertFalse((await InsufficientMonitoringValidator().validate(model)).violations)

    async def test_single_service_skips_multiple_instances_per_host(self):
        model = application_model(services=(Service("app", "."),), source_files={"App.java": ""})
        result = await MultipleInstancesPerHostValidator().validate(model)
        self.assertFalse(result.violations)
        self.assertTrue(result.skipped_reason)
