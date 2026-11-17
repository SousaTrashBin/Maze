"""Legacy Spring and injected Quarkus clients compare verbs with source providers."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.results import Severity
from orchestrator.core.rules import RuleId
from orchestrator.logical_analysis.contracts.rest_compatibility import RestCompatibilityValidator
from orchestrator.pipeline.ingestion import build_application_model
from tests.support.applications import autooas_subject
from tests.support.environment import tool_environment


class ExistingClientMethodAlignmentTests(unittest.IsolatedAsyncioTestCase):
    async def test_rest_template_feign_and_configured_quarkus_methods(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory).resolve()
            autooas_subject(root)
            consumer = root / "consumer/src/main/java/example"
            with (root / "consumer/src/main/resources/application.properties").open("a") as config:
                config.write("quarkus.rest-client.items.url=http://quarkus/edge/v1\n")
            (consumer / "Client.java").write_text(
                """package example;
import org.springframework.web.client.RestTemplate;
import org.springframework.cloud.openfeign.FeignClient;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.eclipse.microprofile.rest.client.inject.RegisterRestClient;
import org.eclipse.microprofile.rest.client.inject.RestClient;
import jakarta.ws.rs.DELETE;
import jakarta.ws.rs.GET;
import jakarta.ws.rs.Path;
class Client {
  private final RestTemplate rest = new RestTemplate();
  private final QuarkusItems items;
  Client(@RestClient QuarkusItems items) { this.items = items; }
  void call(Items feign) {
    rest.postForObject("http://spring/edge/items", null, String.class);
    rest.getForObject("http://spring/edge/items", String.class);
    feign.create();
    feign.wrong();
    items.create();
    items.wrong();
  }
}
@FeignClient(name = "spring", path = "/edge") interface Items {
  @PostMapping("/items") String create();
  @GetMapping("/items") String wrong();
}
@Path("/items") @RegisterRestClient(configKey = "items") interface QuarkusItems {
  @GET String create();
  @DELETE String wrong();
}
"""
            )
            model = await build_application_model(root)
            self.assertIsNone(model.provider_failure)
            operations = [op for op in model.rest.operations if op.file.endswith("Client.java")]
            self.assertEqual(
                [(op.method, op.destination, op.path) for op in operations],
                [
                    ("POST", "spring", "/edge/items"),
                    ("GET", "spring", "/edge/items"),
                    ("POST", "spring", "/edge/items"),
                    ("GET", "spring", "/edge/items"),
                    ("GET", "quarkus", "/edge/v1/items"),
                    ("DELETE", "quarkus", "/edge/v1/items"),
                ],
            )
            result = await RestCompatibilityValidator().validate(model)

            violations = [v for v in result.violations if v.rule_id == RuleId.REST_METHOD]
            source = (consumer / "Client.java").read_text().splitlines()

            def line(fragment):
                return next(index for index, text in enumerate(source, 1) if fragment in text)

            self.assertEqual(
                {(Path(v.file).name, v.line_number, v.severity) for v in violations},
                {
                    (
                        "Client.java",
                        line('rest.getForObject("http://spring/edge/items"'),
                        Severity.ERROR,
                    ),
                    ("Client.java", line('@GetMapping("/items") String wrong()'), Severity.ERROR),
                    ("Client.java", line("@DELETE String wrong()"), Severity.ERROR),
                },
            )
