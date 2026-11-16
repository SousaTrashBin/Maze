"""Qualified bounded request sites retain destinations without claiming reactive payloads."""

import os
import unittest
from dataclasses import replace
from unittest.mock import patch

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.communication.http import verify_destinations
from orchestrator.pipeline.ingestion import build_application_model as prepare
from tests.support.applications import microservices
from tests.support.environment import tool_environment


class WebClientDestinationTests(unittest.IsolatedAsyncioTestCase):
    async def test_unknown_destination_keeps_qualified_fact_and_strict_decoder(self):
        from orchestrator.core.discovery.services import discover_services
        from orchestrator.core.java.extraction import extract_java
        from orchestrator.core.java.protocol import _decode_http_calls
        from orchestrator.core.tooling.errors import ScanError

        with microservices() as target, patch.dict(os.environ, tool_environment()):
            (target / "orders/src/main/java/Unknown.java").write_text(
                "import org.springframework.web.reactive.function.client.WebClient; class Unknown { void call(String url) { WebClient.create().get().uri(url).retrieve(); } }"
            )
            services = discover_services(target)
            facts = await extract_java(target, services)
            call = next(c for c in facts.http_calls if c.file.endswith("Unknown.java"))
            self.assertEqual(call.receiver.value, "webclient")
            self.assertIsNone(call.destination)
            self.assertEqual(call.destinations, ())
            service = next(s for s in services if s.name == "orders")
            malformed = {
                "file": "src/main/java/Unknown.java",
                "line": 1,
                "column": 1,
                "name": "retrieve",
                "receiver": "webclient",
                "arguments": [],
                "destination": None,
                "method": None,
                "default_uri_handler": False,
                "destinations": [{"value": None, "kind": "proven", "path_known": True, "line": 1}],
            }
            with self.assertRaisesRegex(ScanError, "destination alternatives"):
                _decode_http_calls(
                    {"http_calls": [malformed]}, target, target / "orders", service, services
                )

    async def test_factories_constants_templates_and_mutable_or_escaping_clients(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            source = target / "orders/src/main/java/WebCalls.java"
            source.write_text(
                'import org.springframework.web.reactive.function.client.WebClient;\nclass WebCalls {\n static final String BASE = "http://payments";\n void send() {\n  WebClient.create(BASE).get().uri("/items/{id}", 7).retrieve();\n  final WebClient client = WebClient.builder().baseUrl(BASE).build();\n  client.get().uri("/items").retrieve();\n  WebClient.create().get().uri(java.net.URI.create(BASE + "/items")).retrieve();\n  WebClient.create("https://external.example").get().uri("/items").retrieve();\n }\n void changed(WebClient replacement) {\n  WebClient client = WebClient.create(BASE);\n  client = replacement;\n  client.get().uri("/items").retrieve();\n }\n void escaped() {\n  WebClient client = WebClient.create(BASE);\n  leak(client);\n  client.get().uri("/items").retrieve();\n }\n void leak(WebClient client) {}\n @org.springframework.context.annotation.Bean\n @org.springframework.cloud.client.loadbalancer.LoadBalanced\n WebClient.Builder balanced() { return WebClient.builder(); }\n void logical() { balanced().build().get().uri("http://payments/items").retrieve(); }\n}\n'
            )
            prepared = await prepare(target)
            calls = [c for c in prepared.calls if c.file.name == "WebCalls.java"]
            self.assertEqual(
                [c.destination for c in calls],
                ["payments", "payments", "payments", None, None, None, "payments"],
            )
            self.assertTrue(all(c.communication.value == "REACTIVE_HTTP" for c in calls))
            clients = prepared.rest.clients
            first = next(
                b
                for b in clients
                if b.check_id.startswith("webclient-") and b.destination == "payments"
            )
            forged = replace(
                prepared.rest,
                clients=tuple(
                    replace(b, destination="inventory") if b == first else b for b in clients
                ),
            )
            with self.assertRaisesRegex(ValueError, "witness"):
                verify_destinations(
                    target,
                    prepared.services,
                    forged,
                    cache=ExtractionCache(
                        target,
                        java=prepared.java,
                        java_inputs=prepared.java_inputs,
                        java_services=prepared.services,
                    ),
                )
            self.assertTrue(any("reactive" in c.detail.lower() for c in prepared.rest.coverage))

    async def test_registration_and_unrelated_same_name_builders_do_not_create_edges(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            path = target / "orders/src/main/java/Registration.java"
            path.write_text(
                'class WebClient {\n static WebClient create(String url) { return new WebClient(); }\n WebClient get() { return this; }\n WebClient uri(String url) { return this; }\n void retrieve() {}\n}\nclass Registration {\n void local() { WebClient.create("http://inventory").get().uri("/items").retrieve(); }\n void declared() { org.springframework.web.reactive.function.client.WebClient.create("http://inventory"); }\n}\n'
            )
            prepared = await prepare(target)
            self.assertFalse(any(c.file.name == "Registration.java" for c in prepared.calls))
            shadow = target / "orders/src/main/java/Shadow.java"
            shadow.write_text(
                'import org.springframework.web.reactive.function.client.WebClient;\nclass FakeFactory {\n FakeFactory create(String value) { return this; }\n FakeFactory get() { return this; }\n FakeFactory uri(String path) { return this; }\n void retrieve() {}\n}\nclass Shadow { void local(FakeFactory WebClient) { WebClient.create("http://inventory").get().uri("/items").retrieve(); } }\n'
            )
            shadowed = await prepare(target)
            self.assertFalse(any(c.file.name == "Shadow.java" for c in shadowed.calls))

    async def test_injected_builder_uses_unique_local_load_balanced_bean(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            java = target / "orders/src/main/java"
            (java / "ClientConfiguration.java").write_text(
                "package sample;\nimport org.springframework.web.reactive.function.client.WebClient;\n@org.springframework.context.annotation.Configuration\nclass ClientConfiguration {\n @org.springframework.context.annotation.Bean\n @org.springframework.cloud.client.loadbalancer.LoadBalanced\n WebClient.Builder balanced() { return WebClient.builder(); }\n}\n"
            )
            (java / "InjectedClient.java").write_text(
                'package sample;\nimport org.springframework.web.reactive.function.client.WebClient;\n@org.springframework.stereotype.Component\nclass InjectedClient {\n private final WebClient.Builder builder;\n private String hostname = "http://payments/";\n InjectedClient(WebClient.Builder builder) { this.builder = builder; }\n void setHostname(String hostname) { this.hostname = hostname; }\n Object third() {\n  return builder.build().get().uri(hostname + "items").retrieve().bodyToMono(String.class);\n }\n Object first(int id) {\n  return builder.build().get().uri("http://payments/items/{id}", id)\n   .retrieve().bodyToMono(String.class);\n }\n Object second() {\n  return this.builder.build().get().uri("http://inventory/items")\n   .retrieve().bodyToFlux(String.class);\n }\n}\n'
            )
            prepared = await prepare(target)
            calls = [c for c in prepared.calls if c.file.name == "InjectedClient.java"]
            self.assertEqual([c.destination for c in calls], [None, "payments", "inventory"])
            self.assertTrue(all(c.communication.value == "REACTIVE_HTTP" for c in calls))
            facts = prepared.java
            assert facts is not None
            self.assertFalse(any(r.file.endswith("/InjectedClient.java") for r in facts.responses))

    async def test_unsafe_or_ambiguous_injected_builders_keep_destinations_unknown(self):
        bean = "import org.springframework.web.reactive.function.client.WebClient;\n@org.springframework.context.annotation.Configuration\nclass ClientConfiguration {\n @org.springframework.context.annotation.Bean\n @org.springframework.cloud.client.loadbalancer.LoadBalanced\n WebClient.Builder balanced() { return WebClient.builder(); }\n}\n"
        client = 'import org.springframework.web.reactive.function.client.WebClient;\n@org.springframework.stereotype.Component\nclass InjectedClient {\n private final WebClient.Builder builder;\n InjectedClient(WebClient.Builder builder) { this.builder = builder; }\n void call() { builder.build().get().uri("http://payments/items").retrieve(); }\n}\n'
        cases = {
            "mutable field": (bean, client.replace("private final", "private")),
            "builder mutation": (
                bean,
                client.replace(
                    "void call() {", 'void call() { builder.baseUrl("http://inventory");'
                ),
            ),
            "builder escape": (
                bean,
                client.replace("void call() {", "void call() { leak(builder);").replace(
                    " void call()", " void leak(Object value) {}\n void call()"
                ),
            ),
            "constructor mutation": (
                bean,
                client.replace(
                    "this.builder = builder;",
                    'this.builder = builder; builder.baseUrl("http://inventory");',
                ),
            ),
            "qualified injection": (
                bean,
                client.replace(
                    "InjectedClient(WebClient.Builder builder)",
                    'InjectedClient(@org.springframework.beans.factory.annotation.Qualifier("balanced") WebClient.Builder builder)',
                ),
            ),
            "competing beans": (
                bean.replace(
                    " WebClient.Builder balanced()",
                    ' @org.springframework.beans.factory.annotation.Qualifier("first")\n WebClient.Builder balanced()',
                ).replace(
                    "class ClientConfiguration {",
                    'class ClientConfiguration {\n @org.springframework.context.annotation.Bean\n @org.springframework.cloud.client.loadbalancer.LoadBalanced\n @org.springframework.beans.factory.annotation.Qualifier("second")\n WebClient.Builder competing() { return WebClient.builder(); }',
                ),
                client,
            ),
            "customized bean": (
                bean.replace(
                    "return WebClient.builder();",
                    'return WebClient.builder().baseUrl("http://inventory");',
                ),
                client,
            ),
            "factory result escapes": (
                bean.replace(
                    "class ClientConfiguration {",
                    'class ClientConfiguration { void mutate() { balanced().baseUrl("http://inventory"); }',
                ),
                client,
            ),
            "missing bean": ("class ClientConfiguration {}", client),
            "other consumer mutates singleton": (
                bean,
                client
                + '@org.springframework.stereotype.Component\nclass Mutator {\n private final WebClient.Builder shared;\n Mutator(WebClient.Builder shared) { this.shared = shared; }\n void mutate() { shared.baseUrl("http://inventory"); }\n}\n',
            ),
        }
        for label, (configuration, source) in cases.items():
            with self.subTest(label=label), microservices() as target:
                with patch.dict(os.environ, tool_environment()):
                    java = target / "orders/src/main/java"
                    (java / "ClientConfiguration.java").write_text(configuration)
                    (java / "InjectedClient.java").write_text(source)
                    prepared = await prepare(target)
                    calls = [c for c in prepared.calls if c.file.name == "InjectedClient.java"]
                    self.assertEqual(len(calls), 1)
                    self.assertIsNone(calls[0].destination)
