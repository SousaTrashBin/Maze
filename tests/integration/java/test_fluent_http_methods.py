"""Source-only Spring fluent clients compared with Spring MVC and JAX-RS routes."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.communication.http import verify_destinations
from orchestrator.core.communication.topology import CommunicationKind
from orchestrator.core.results import Severity
from orchestrator.core.rules import RuleId
from orchestrator.logical_analysis.contracts.rest_compatibility import RestCompatibilityValidator
from orchestrator.pipeline.ingestion import build_application_model
from tests.support.applications import autooas_subject
from tests.support.environment import tool_environment


class FluentHttpMethodsTests(unittest.IsolatedAsyncioTestCase):
    async def test_fluent_routes_methods_and_unresolved_evidence(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory).resolve()
            autooas_subject(root)
            spring = root / "spring/src/main/java/example"
            (spring / "ItemRoutes.java").write_text(
                """package example;
import org.springframework.web.bind.annotation.*;
@RestController class ItemRoutes {
  @GetMapping("/details/{id}") String details(@PathVariable String id) { return id; }
  @GetMapping("/alternate/{id}") String alternate(@PathVariable String id) { return id; }
  @PostMapping("/alternate/current") String current() { return ""; }
}
"""
            )
            java = root / "consumer/src/main/java/example"
            source = """package example;
import org.springframework.web.reactive.function.client.WebClient;
import org.springframework.web.client.RestClient;
import org.springframework.http.HttpMethod;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.stereotype.Service;
@SpringBootApplication class Application {}
@Service class Client {
  private final RestClient rest;
  private final String unrelated;
  Client(RestClient.Builder builder, String unrelated) {
    this.rest = builder.baseUrl("http://quarkus/edge/v1").build();
    this.unrelated = unrelated;
  }
  void request(HttpMethod dynamic, String path) {
    WebClient.create("http://spring/edge").post().uri("/items").retrieve().bodyToMono(Integer.class);
    RestClient.create().get().uri("http://spring/edge/items").retrieve().body(Integer.class);
    rest.delete().uri("/items").exchange((request, response) -> null);
    rest.get().uri("/items").retrieve().onStatus(status -> false, (request, response) -> {}).toEntity(String.class);
    WebClient.builder().baseUrl("http://quarkus").build().put().uri("/edge/v1/items").exchangeToMono(response -> response.bodyToMono(String.class));
    WebClient.create("http://spring/edge").method(HttpMethod.PATCH).uri("/details/{key}", path).retrieve();
    RestClient.create("http://spring/edge").method(org.springframework.http.HttpMethod.GET).uri("/details/{key}", path).retrieve().toBodilessEntity();
    RestClient.create("http://spring/edge").get().uri("/alternate/current").retrieve().toBodilessEntity();
    WebClient.create("http://spring/edge").delete().uri("/alternate/{id}", path).retrieve();
    WebClient.create("http://spring/edge").get().uri("/absent").retrieve();
    RestClient.create("http://spring/edge").method(dynamic).uri("/items").retrieve().toBodilessEntity();
    RestClient.create("http://spring/edge").get().uri("/items", uri -> uri.path(path).build()).retrieve().toBodilessEntity();
    WebClient.builder().filter(null).build().get().uri("http://spring/edge/items").retrieve();
    RestClient.create().get().uri("http://[broken/items").retrieve().toBodilessEntity();
    RestClient.create("http://spring/edge").get().uri(java.net.URI.create("/items")).retrieve().toBodilessEntity();
    RestClient.create("http://spring/edge").get().uri(path).retrieve().toBodilessEntity();
    RestClient.create().get().uri("http://spring/edge/items" + path).retrieve().toBodilessEntity();
    WebClient.create("http://spring/edge/items" + path).get().uri("/items").retrieve();
    RestClient.create("http://spring/edge").head().uri("/items").retrieve().toBodilessEntity();
    RestClient.create("http://spring/edge").get().uri("/items");
    RestClient.create("http://spring/edge").get().uri("/items").retrieve();
    RestClient.create("http://spring/edge").get().uri("/items").retrieve().onStatus(status -> false, (request, response) -> {});
  }
}
"""
            (java / "Client.java").write_text(source)
            (java / "BootWeb.java").write_text(
                """package example;
import org.springframework.web.reactive.function.client.WebClient;
import org.springframework.stereotype.Service;
@Service class BootWeb {
  private final WebClient.Builder builder;
  BootWeb(WebClient.Builder builder) { this.builder = builder; }
  void call() { builder.baseUrl("http://quarkus/edge/v1").build().get().uri("/items").retrieve(); }
}
"""
            )
            (java / "SharedBuilder.java").write_text(
                """package example;
import org.springframework.web.client.RestClient;
import org.springframework.stereotype.Service;
@Service class SharedBuilder {
  private final RestClient.Builder builder;
  SharedBuilder(RestClient.Builder builder) { this.builder = builder; }
  void first() { builder.baseUrl("http://quarkus/edge/v1").build().put().uri("/items").retrieve().toBodilessEntity(); }
  void second() { builder.baseUrl("http://spring/edge").build().put().uri("/items").retrieve().toBodilessEntity(); }
}
"""
            )
            (java / "Fake.java").write_text(
                """package example;
class RestClient {
  static RestClient create(String base) { return new RestClient(); }
  RestClient get() { return this; }
  RestClient uri(String path) { return this; }
  void retrieve() {}
}
class Fake {
  void send() { RestClient.create("http://spring/edge").get().uri("/items").retrieve(); }
}
"""
            )
            model = await build_application_model(root)
            self.assertIsNone(model.provider_failure)
            self.assertEqual({c.service for c in model.generated_contracts}, {"spring", "quarkus"})
            result = await RestCompatibilityValidator().validate(model)

            def line(fragment):
                return next(i for i, text in enumerate(source.splitlines(), 1) if fragment in text)

            self.assertEqual(
                {
                    v.line_number: v.severity
                    for v in result.violations
                    if v.file.endswith("/Client.java")
                },
                {
                    line('.get().uri("http://spring/edge/items'): Severity.ERROR,
                    line("rest.delete"): Severity.ERROR,
                    line(".build().put"): Severity.ERROR,
                    line("HttpMethod.PATCH"): Severity.WARNING,
                },
            )
            self.assertTrue(all(v.rule_id == RuleId.REST_METHOD for v in result.violations))
            gaps = {}
            for gap in result.coverage:
                if gap.file.endswith("/Client.java"):
                    gaps.setdefault(gap.line, []).append(gap.detail)
            for fragment, detail in (
                ("/absent", "route family"),
                ("/alternate/current", "Multiple producer paths"),
                ('"/alternate/{id}"', "Multiple producer paths"),
                ("method(dynamic)", "method could not be resolved"),
                ("uri ->", "destination or path"),
                (".filter(", "destination or path"),
                ("[broken", "destination or path"),
                ("URI.create", "destination or path"),
                ("uri(path)", "destination or path"),
                ('uri("http://spring/edge/items" + path)', "destination or path"),
                ('create("http://spring/edge/items" + path)', "destination or path"),
                (".head()", "method could not be resolved"),
            ):
                with self.subTest(fragment=fragment):
                    self.assertTrue(any(detail in gap for gap in gaps[line(fragment)]))
            operations = {
                c.line: c for c in model.rest.operations if c.file.endswith("/Client.java")
            }
            for fragment, method, destination, path in (
                (".post()", "POST", "spring", "/edge/items"),
                ("rest.get()", "GET", "quarkus", "/edge/v1/items"),
                ("HttpMethod.GET", "GET", "spring", "/edge/details/{key}"),
            ):
                op = operations[line(fragment)]
                self.assertEqual((op.method, op.destination, op.path), (method, destination, path))
                self.assertTrue(op.method_only)
            calls = [
                c
                for c in model.calls
                if c.file.name in {"Client.java", "BootWeb.java", "Fake.java"}
            ]
            self.assertFalse(any(c.file.name == "Fake.java" for c in calls))
            self.assertEqual(
                [c.destination for c in model.calls if c.file.name == "SharedBuilder.java"],
                [None, None],
            )
            self.assertFalse(any(v.file.endswith("/SharedBuilder.java") for v in result.violations))
            self.assertEqual(len(calls), 20)
            self.assertEqual(len(calls), len({(c.file, c.line) for c in calls}))
            boot_web = next(c for c in calls if c.file.name == "BootWeb.java")
            self.assertEqual(
                (boot_web.destination, boot_web.communication),
                ("quarkus", CommunicationKind.REACTIVE_HTTP),
            )
            rest_call = next(
                c for c in calls if c.file.name == "Client.java" and c.line == line("rest.delete")
            )
            self.assertEqual(
                (rest_call.destination, rest_call.communication),
                ("quarkus", CommunicationKind.SYNCHRONOUS_HTTP),
            )
            verify_destinations(
                root,
                model.services,
                model.rest,
                cache=ExtractionCache(
                    root,
                    java=model.java,
                    java_inputs=model.java_inputs,
                    java_services=model.services,
                ),
            )
            self.assertFalse(list(root.rglob("*.class")))
