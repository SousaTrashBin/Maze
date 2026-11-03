"""Configured MicroProfile clients retain bounded static-discovery evidence."""

import json
import os
import unittest
from unittest.mock import patch

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.communication.http import extract_rest, with_java_facts
from orchestrator.core.discovery.deployment import load_context
from orchestrator.core.discovery.services import discover_services
from orchestrator.core.java.extraction import extract_java
from tests.support.applications import microservices
from tests.support.environment import tool_environment


class ConfiguredStorkClientTests(unittest.IsolatedAsyncioTestCase):
    async def extract(self, target, properties, *, profile="prod"):
        config = target / "orders/src/main/resources/application.properties"
        config.write_text("quarkus.application.name=orders\n" + properties)
        java = target / "orders/src/main/java"
        for name, annotation in (
            ("HeroRestClient", '@RegisterRestClient(configKey="hero-client")'),
            ("NarrationClient", "@RegisterRestClient"),
        ):
            (java / (name + ".java")).write_text(
                "package example;\nimport jakarta.ws.rs.*;\n"
                "import org.eclipse.microprofile.rest.client.inject.RegisterRestClient;\n"
                'import io.smallrye.mutiny.Uni;\n@Path("/api/heroes")\n'
                + annotation
                + "\npublic interface "
                + name
                + ' { @GET @Path("/hello") Uni<String> hello(); }\n'
            )
        context = target / "context.json"
        context.write_text(
            json.dumps(
                {
                    "schema_version": 4,
                    "name": "explicit-static-discovery",
                    "sources": ["orders/src/main/resources/application.properties"],
                    "compose_files": [],
                    "compose_profiles": [],
                    "aliases": [["payment-copy", "payments"]],
                    "services": [
                        {
                            "root": name,
                            "framework": "quarkus" if name == "orders" else "spring",
                            "profile": profile,
                            "config_files": [f"{name}/src/main/resources/application.properties"],
                            "environment": {},
                        }
                        for name in ("orders", "payments", "inventory")
                    ],
                    "routes": [],
                }
            )
        )
        cache = ExtractionCache(target, deployment_context=load_context(target, context))
        services = discover_services(target, cache=cache)
        facts = await extract_java(target, services, cache=cache)
        return with_java_facts(extract_rest(target, services, facts, cache=cache), facts)

    async def test_config_key_and_fully_qualified_urls_resolve_all_static_endpoints(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            rest = await self.extract(
                target,
                "quarkus.rest-client.hero-client.url=stork://heroes/base\n"
                'quarkus.rest-client."example.NarrationClient".url=stork://heroes/base\n'
                "quarkus.stork.heroes.service-discovery.type=static\n"
                "quarkus.stork.heroes.service-discovery.address-list=payments:8080,payment-copy:8080\n",
            )
            bindings = [
                b
                for b in rest.clients
                if b.file.rsplit("/", 1)[-1] in {"HeroRestClient.java", "NarrationClient.java"}
            ]
            self.assertEqual(len(bindings), 2)
            self.assertEqual({b.destination for b in bindings}, {"payments"})
            self.assertTrue(all(b.line > 0 and "Stork" in b.resolution_detail for b in bindings))
            operations = [
                op
                for op in rest.operations
                if op.file.rsplit("/", 1)[-1] in {"HeroRestClient.java", "NarrationClient.java"}
            ]
            self.assertEqual({op.path for op in operations}, {"/base/api/heroes/hello"})
            self.assertTrue(all(op.destination == "payments" for op in operations))
            self.assertTrue(all(op.routing_sources for op in operations))
            self.assertEqual(
                {
                    c.file.rsplit("/", 1)[-1]
                    for c in rest.coverage
                    if "response type or reactive payload" in c.detail
                },
                {"HeroRestClient.java", "NarrationClient.java"},
            )

    async def test_unresolved_static_inputs_cannot_fall_back_to_stork_service_name(self):
        cases = {
            "missing list": "",
            "localhost": "localhost:8083",
            "loopback": "127.0.0.1:8083",
            "missing port": "payments",
            "unknown port": "payments:${UNKNOWN_PORT}",
            "invalid port": "payments:99999",
            "mixed owners": "payments:8080,inventory:8080",
            "ambiguous owner": "payments:8080",
            "unknown owner": "payments:8080,unknown:8080",
            "fuzzy owner": "payment:8080",
        }
        for name, addresses in cases.items():
            with (
                self.subTest(name=name),
                microservices() as target,
                patch.dict(os.environ, tool_environment()),
            ):
                if name == "ambiguous owner":
                    (target / "inventory/src/main/resources/application.properties").write_text(
                        "spring.application.name=payments\n"
                    )
                rest = await self.extract(
                    target,
                    "quarkus.rest-client.hero-client.url=stork://payments\n"
                    "example.NarrationClient/mp-rest/url=stork://payments\n"
                    "quarkus.stork.payments.service-discovery.type=static\n"
                    + (
                        "quarkus.stork.payments.service-discovery.address-list=" + addresses + "\n"
                        if addresses
                        else ""
                    ),
                )
                bindings = [
                    b
                    for b in rest.clients
                    if b.file.rsplit("/", 1)[-1] in {"HeroRestClient.java", "NarrationClient.java"}
                ]
                self.assertEqual(len(bindings), 2)
                self.assertTrue(all(b.destination is None for b in bindings))
                self.assertTrue(any("Stork" in c.detail for c in rest.coverage))

    async def test_unsupported_discovery_profiles_and_unknown_configuration_sources(self):
        for extra in (
            "quarkus.stork.payments.service-discovery.type=consul\n",
            "quarkus.profile=dev\n",
            "spring.config.import=configserver:http://unknown\n",
        ):
            with (
                self.subTest(extra=extra),
                microservices() as target,
                patch.dict(os.environ, tool_environment()),
            ):
                rest = await self.extract(
                    target,
                    "quarkus.rest-client.hero-client.url=stork://payments\n"
                    "example.NarrationClient/mp-rest/uri=stork://payments\n"
                    "quarkus.stork.payments.service-discovery.type=static\n"
                    "quarkus.stork.payments.service-discovery.address-list=payments:8080\n" + extra,
                )
                self.assertTrue(
                    all(
                        b.destination is None
                        for b in rest.clients
                        if b.file.rsplit("/", 1)[-1]
                        in {"HeroRestClient.java", "NarrationClient.java"}
                    )
                )
