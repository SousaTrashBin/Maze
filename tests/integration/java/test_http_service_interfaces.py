"""Registered Spring HTTP Service interfaces use the source-only route validator."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.java.models import HttpReceiverKind
from orchestrator.core.results import Severity
from orchestrator.core.rules import RuleId
from orchestrator.logical_analysis.contracts.rest_compatibility import RestCompatibilityValidator
from orchestrator.pipeline.ingestion import build_application_model
from tests.support.applications import autooas_subject
from tests.support.environment import tool_environment


class HttpServiceInterfaceTests(unittest.IsolatedAsyncioTestCase):
    async def test_registered_proxies_match_provider_paths_and_verbs(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory).resolve()
            autooas_subject(root)
            consumer = root / "consumer"
            pom = consumer / "pom.xml"
            pom.write_text(pom.read_text().replace("3.4.0", "4.0.0"))
            config = consumer / "src/main/resources/application.properties"
            config.write_text(
                config.read_text()
                + "endpoint=http://spring/edge\n"
                + "spring.http.serviceclient.items.base-url=${endpoint}\n"
                + "spring.http.serviceclient.default.base-url=http://quarkus/edge/v1\n"
            )
            java = consumer / "src/main/java/example"
            (java / "ItemServices.java").write_text(
                """package example;
import java.net.URI;
import org.springframework.http.HttpMethod;
import org.springframework.web.util.UriBuilderFactory;
import org.springframework.web.service.annotation.HttpExchange;
import org.springframework.web.service.annotation.GetExchange;
import org.springframework.web.service.annotation.PostExchange;
@HttpExchange(url = "/", method = "POST") interface Items {
  @HttpExchange("items") String create();
  @GetExchange("items") String wrongMethod();
  @PostExchange("items") String dynamicUri(URI uri);
  @PostExchange("items") String dynamicFactory(UriBuilderFactory uriFactory);
  @PostExchange("items") String dynamicVerb(HttpMethod method);
  @HttpExchange(url = "items", method = "HEAD") String head();
  @HttpExchange(url = "items", method = "OPTIONS") String options();
}
interface CurrentItems {
  @GetExchange("/items") String list();
}
interface InheritedItems extends CurrentItems {}
interface StaleItems {
  @PostExchange("/items") String wrongVerb();
}
interface AbsoluteItems {
  @org.springframework.web.service.annotation.PostExchange("http://spring/edge/items")
  String create();
}
interface SharedOnly {
  @GetExchange("http://spring/edge/items") String unregistered();
}
"""
            )
            (java / "Client.java").write_text(
                """package example;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.web.service.registry.ImportHttpServices;
import org.springframework.web.service.invoker.HttpServiceProxyFactory;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.support.RestClientAdapter;
import org.springframework.web.client.RestTemplate;
import org.springframework.web.client.support.RestTemplateAdapter;
import org.springframework.web.reactive.function.client.WebClient;
import org.springframework.web.reactive.function.client.support.WebClientAdapter;
@SpringBootApplication
@ImportHttpServices(group = "items", types = {Items.class})
@ImportHttpServices({CurrentItems.class, InheritedItems.class})
@ImportHttpServices(basePackages = "example.others")
class Client {
  StaleItems web() {
    return HttpServiceProxyFactory.builderFor(
        WebClientAdapter.create(WebClient.create("http://quarkus/edge/v1"))
    ).build().createClient(StaleItems.class);
  }
  Items rest() {
    var builder = RestClient.builder();
    var client = builder.baseUrl("http://spring/edge").build();
    var adapter = RestClientAdapter.create(client);
    var factoryBuilder = HttpServiceProxyFactory.builderFor(adapter);
    var factory = factoryBuilder.build();
    return factory.createClient(Items.class);
  }
  AbsoluteItems template() {
    return HttpServiceProxyFactory.builderFor(RestTemplateAdapter.create(new RestTemplate()))
        .build().createClient(AbsoluteItems.class);
  }
  StaleItems dynamicType(Class<StaleItems> type) {
    return HttpServiceProxyFactory.builderFor(WebClientAdapter.create(WebClient.create("http://quarkus/edge/v1")))
        .build().createClient(type);
  }
  StaleItems customized() {
    return HttpServiceProxyFactory.builderFor(WebClientAdapter.create(WebClient.create("http://quarkus/edge/v1")))
        .customArgumentResolver(null).build().createClient(StaleItems.class);
  }
  StaleItems dynamic(String destination) {
    return HttpServiceProxyFactory.builderFor(WebClientAdapter.create(WebClient.create(destination)))
        .build().createClient(StaleItems.class);
  }
}
"""
            )
            model = await build_application_model(root)
            self.assertIsNone(model.provider_failure)
            self.assertEqual({c.service for c in model.generated_contracts}, {"spring", "quarkus"})
            operations = [
                op for op in model.rest.operations if op.receiver is HttpReceiverKind.HTTP_SERVICE
            ]
            self.assertEqual(
                len(operations), 18, [(op.line, op.call_name, op.path) for op in operations]
            )
            self.assertTrue(all(op.method_only for op in operations))
            self.assertTrue(all(op.file.endswith("/Client.java") for op in operations))
            self.assertFalse(any("unregistered" in (op.call_name or "") for op in operations))
            creates = [op for op in operations if op.call_name == "example.Items.create()"]
            self.assertEqual(
                [(op.destination, op.method, op.path) for op in creates],
                [("spring", "POST", "/edge/items"), ("spring", "POST", "/edge/items")],
            )
            self.assertTrue(
                any(op.destination == "quarkus" and op.method == "GET" for op in operations)
            )
            self.assertTrue(
                any(
                    op.call_name == "example.AbsoluteItems.create()" and op.destination == "spring"
                    for op in operations
                )
            )
            for op in operations:
                if any(
                    name in (op.call_name or "") for name in ("dynamicVerb", "head()", "options()")
                ):
                    self.assertEqual(op.method, "*")
                if any(name in (op.call_name or "") for name in ("dynamicUri", "dynamicFactory")):
                    self.assertIsNone(op.path)
            stale = [op for op in operations if op.call_name == "example.StaleItems.wrongVerb()"]
            self.assertEqual(
                [(op.destination, op.method, op.path) for op in stale],
                [("quarkus", "POST", "/edge/v1/items"), (None, "POST", None)],
            )
            result = await RestCompatibilityValidator().validate(model)
            self.assertCountEqual(
                [violation.line_number for violation in result.violations],
                [
                    op.line
                    for op in operations
                    if op.destination
                    and op.call_name
                    in {
                        "example.Items.wrongMethod()",
                        "example.StaleItems.wrongVerb()",
                    }
                ],
            )
            self.assertTrue(
                all(
                    violation.rule_id == RuleId.REST_METHOD and violation.severity == Severity.ERROR
                    for violation in result.violations
                )
            )
            self.assertTrue(
                any("method could not be resolved" in gap.detail for gap in result.coverage)
            )
            self.assertTrue(any("destination or path" in gap.detail for gap in result.coverage))
            self.assertTrue(
                any(
                    "Spring HTTP Service package scanning is unresolved" in gap.detail
                    for gap in result.coverage
                )
            )
            self.assertEqual(
                sum(
                    "Spring HTTP Service proxy needs a class literal" in gap.detail
                    for gap in result.coverage
                ),
                2,
            )
            self.assertTrue(
                any(
                    "Inherited Spring HTTP Service mappings" in gap.detail
                    for gap in result.coverage
                )
            )
            self.assertFalse(list(root.rglob("*.class")))
