"""Literature-driven logical checks with real scanning and JavaParser facts."""

import os
import unittest
from unittest.mock import patch

import yaml

from orchestrator.core.communication.http import rest_facts
from orchestrator.core.communication.topology import extract_topology
from orchestrator.logical_analysis.contracts.api_versioning import ApiVersioningValidator
from orchestrator.logical_analysis.contracts.controller_layering import (
    ControllerLayeringValidator,
)
from orchestrator.logical_analysis.contracts.rest_compatibility import (
    RestCompatibilityValidator,
)
from orchestrator.logical_analysis.graph.chatty_calls import ChattyCallsValidator
from orchestrator.logical_analysis.infrastructure.shared_persistency import (
    SharedPersistencyValidator,
)
from tests.support.applications import microservices
from tests.support.environment import tool_environment
from tests.support.ingestion import captured_model


class LogicalLiteratureTests(unittest.IsolatedAsyncioTestCase):
    async def test_hardcoded_destinations_require_qualified_http_sites_and_literal_authorities(
        self,
    ):
        from orchestrator.logical_analysis.infrastructure.hardcoded_endpoints import (
            HardcodedEndpointsValidator,
        )

        with microservices() as target, patch.dict(os.environ, tool_environment()):
            path = target / "orders/src/main/java/Destinations.java"
            path.write_text(
                "import org.springframework.web.client.RestTemplate;\n"
                "class Destinations {\n"
                'static final String BASE = "http://payments:8080/";\n'
                'static final String UNUSED = "http://unused:9000/";\n'
                'String example = "http://127.0.0.9:9000/";\n'
                'String configured = System.getenv("ENDPOINT");\n'
                "RestTemplate rest;\n"
                "void call(String suffix) {\n"
                'rest.getForObject("http://127.0.0.1:8080/items", String.class);\n'
                'rest.getForObject("https://localhost:8443/items", String.class);\n'
                'rest.getForObject("http://payments:8080/items", String.class);\n'
                "rest.getForObject(BASE + suffix, String.class);\n"
                'rest.getForObject("http://" + "inventory:8081/" + suffix, String.class);\n'
                'rest.getForObject(configured + "/items", String.class);\n'
                'rest.getForObject("http://payments/items", String.class);\n'
                'rest.getForObject("ftp://payments:9000/items", String.class);\n'
                'rest.getForObject("http://${HOST}:8080/items", String.class);\n'
                'rest.getForObject("http://payments:8080/items", String.class); rest.getForObject("http://payments:8080/items", String.class);\n'
                "} }\n"
            )
            model = await captured_model(target)
            self.assertIsNone(model.extraction_failure)
            result = await HardcodedEndpointsValidator().validate(model)
            findings = [f for f in result.violations if f.file.endswith(path.name)]
            self.assertEqual([f.line_number for f in findings], [9, 10, 11, 12, 13, 18, 18])
            self.assertTrue(
                all("hardcoded destination coupling" in f.issue.lower() for f in findings)
            )
            self.assertEqual(len({f.presentation.identity for f in findings}), 7)

    async def test_effective_clients_keep_rest_and_graph_destinations_consistent(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            directory = target / "orders/src/main/java"
            cases = {
                "Qualified": '@org.springframework.cloud.openfeign.FeignClient(name="payments") interface Qualified { @GetMapping("/items") Integer get(); }',
                "FeignOverride": '@org.springframework.cloud.openfeign.FeignClient(name="payments", url="http://inventory/api") interface Override { @GetMapping("/items") Integer get(); }',
                "Quarkus": '@org.eclipse.microprofile.rest.client.inject.RegisterRestClient(configKey="payments", baseUri="http://inventory/api") interface Quarkus { @GET @Path("/items") Integer get(); }',
                "Dynamic": '@org.springframework.cloud.openfeign.FeignClient(name="payments", url=ENDPOINT) interface Dynamic { @GetMapping("/items") Integer get(); }',
            }
            for name, source in cases.items():
                (directory / f"{name}.java").write_text(source)
            graph = await extract_topology(target)
            expected = {
                "Qualified": "payments",
                "FeignOverride": "inventory",
                "Quarkus": "inventory",
                "Dynamic": None,
            }
            for name, destination in expected.items():
                calls = [call for call in graph.graph["calls"] if call.file.name == f"{name}.java"]
                self.assertEqual([call.destination for call in calls], [destination])
            self.assertTrue(
                any(issue.file.endswith("Dynamic.java") for issue in graph.graph["coverage"])
            )
            # A default configuration override still takes precedence over baseUri.
            config = target / "orders/src/main/resources/application.properties"
            config.write_text(
                config.read_text() + "\nquarkus.rest-client.payments.url=http://payments/api\n"
            )
            graph = await extract_topology(target)
            self.assertEqual(
                [c.destination for c in graph.graph["calls"] if c.file.name == "Quarkus.java"],
                ["payments"],
            )

            config.write_text(
                config.read_text().replace("http://payments/api", "http://inventory/api")
            )
            graph = await extract_topology(target)
            self.assertEqual(
                [c.destination for c in graph.graph["calls"] if c.file.name == "Qualified.java"],
                ["payments"],
            )
            self.assertEqual(
                [c.destination for c in graph.graph["calls"] if c.file.name == "Quarkus.java"],
                ["inventory"],
            )

    async def test_additional_http_verbs_check_routes_without_treating_map_put_as_http(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            path = target / "orders/src/main/java/MoreVerbs.java"
            path.write_text(
                'class Repository { void delete(String id) {} } class MoreVerbs { org.springframework.web.client.RestTemplate rest; java.util.Map<String, String> map; Repository repository; void call() { rest.delete("http://payments/removed"); rest.put("http://payments/items", "body"); rest.headForHeaders("http://payments/items"); rest.optionsForAllow("http://payments/items"); map.put("key", "value"); repository.delete("id"); } }'
            )
            operations = [
                op
                for op in (await rest_facts(target)).operations
                if op.file.endswith("MoreVerbs.java")
            ]
            self.assertEqual([op.method for op in operations], ["DELETE", "PUT", "HEAD", "OPTIONS"])
            graph = await extract_topology(target)
            self.assertEqual(len([c for c in graph.graph["calls"] if c.file.name == path.name]), 4)
            (target / "payments/openapi.yaml").write_text(
                yaml.safe_dump(
                    {
                        "openapi": "3.0.3",
                        "paths": {"/items": {"put": {"responses": {"204": {"description": "ok"}}}}},
                    }
                )
            )
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            self.assertTrue(
                any("does not declare REST path /removed" in v.issue for v in result.violations)
            )
            self.assertTrue(
                any("does not declare HEAD /items" in v.issue for v in result.violations)
            )

    async def test_quarkus_messaging_is_uncovered_and_text_block_examples_are_ignored(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            directory = target / "orders/src/main/java"
            (directory / "Messaging.java").write_text(
                'class Messaging { @org.eclipse.microprofile.reactive.messaging.Channel("orders") org.eclipse.microprofile.reactive.messaging.Emitter<String> emitter; void send() { emitter.send("item"); } }'
            )
            (directory / "Documentation.java").write_text(
                'class Documentation { String example = """\n@Channel("orders") Emitter<String> emitter;\n"""; }'
            )
            graph = await extract_topology(target)
            self.assertTrue(
                any(issue.file.endswith("Messaging.java") for issue in graph.graph["coverage"])
            )
            self.assertFalse(
                any(issue.file.endswith("Documentation.java") for issue in graph.graph["coverage"])
            )

    async def test_dynamic_database_urls_retain_uncertainty(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            for service in ("orders", "payments"):
                (target / f"{service}/src/main/resources/application.properties").write_text(
                    f"spring.application.name={service}\nspring.datasource.url=jdbc:postgresql://${{DB_HOST}}/shared\n"
                )
            result = await SharedPersistencyValidator().validate(await captured_model(target))
            self.assertFalse(result.violations)
            self.assertEqual(len(result.coverage), 2)
            self.assertTrue(all("Database identity" in issue.detail for issue in result.coverage))

    async def test_versioning_combines_declaration_paths_and_routing_conditions(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            directory = target / "orders/src/main/java"
            sources = {
                "Header": '@RestController class Header { @GetMapping(value="/items", headers="X-API-Version=1") Integer get() { return 1; } }',
                "Media": '@RestController class Media { @GetMapping(value="/items", produces="application/vnd.items.v1+json") Integer get() { return 1; } }',
                "ClassPath": '@jakarta.ws.rs.Path("/v1/items") class ClassPath { @jakarta.ws.rs.GET Integer get() { return 1; } }',
                "Missing": '@jakarta.ws.rs.Path("/items") class Missing { @jakarta.ws.rs.GET Integer get() { return 1; } }',
                "Constant": "@Path(PREFIX) class Constant { @GET Integer get() { return 1; } }",
            }
            for name, source in sources.items():
                (directory / f"{name}.java").write_text(source)
            result = await ApiVersioningValidator().validate(await captured_model(target))
            self.assertEqual(
                [v.file.rsplit("/", 1)[-1] for v in result.violations], ["Missing.java"]
            )
            self.assertTrue(any(issue.file.endswith("Constant.java") for issue in result.coverage))

    async def test_controller_layering_is_scoped_to_each_declaration(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            (target / "orders/src/main/java/Controllers.java").write_text(
                '@RestController class Direct { ItemRepository repository; } @RestController class Layered { ItemRepository repository; ItemService service; } @jakarta.ws.rs.Path("/items") class Quarkus { ItemRepository repository; }'
            )
            result = await ControllerLayeringValidator().validate(await captured_model(target))
            self.assertEqual(len(result.violations), 2)
            self.assertTrue(any("'Direct'" in v.issue for v in result.violations))
            self.assertTrue(any("'Quarkus'" in v.issue for v in result.violations))
            self.assertFalse(any("'Layered'" in v.issue for v in result.violations))

    async def test_controller_layering_retains_qualified_direct_repository_witnesses(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            (target / "orders/src/main/java/Controllers.java").write_text("""
                package example;
                @org.springframework.stereotype.Repository
                interface ItemRepository { void save(); }
                class Helper { void save() {} }
                @RestController class Direct {
                    private final ItemRepository repository;
                    Direct(ItemRepository repository) { this.repository = repository; }
                    void send() { repository.save(); this.repository.save(); }
                    void shadow(Helper repository) { repository.save(); }
                    void local() { Helper repository = new Helper(); repository.save(); }
                    void alias() { ItemRepository other = repository; other.save(); }
                    class Nested { void call() { repository.save(); } }
                    void anonymous() { new Runnable() { public void run() { repository.save(); } }; }
                }
                @RestController class NamedOnly { UnknownRepository repository; }
                @RestController class Layered { ItemRepository repository; ItemService service; void call() { repository.save(); } }
                class PretendRepository { void save() {} }
                @RestController class Lookalike { PretendRepository repository; void call() { repository.save(); } }
                interface CatalogRepository extends org.springframework.data.repository.CrudRepository<Object, Long> { void custom(); }
                @RestController class SpringData { CatalogRepository repository; void call() { repository.custom(); } }
                @RestController class DirectSpringData { org.springframework.data.repository.CrudRepository<Object, Long> repository; void call() { repository.findAll(); } }
            """)
            model = await captured_model(target)
            result = await ControllerLayeringValidator().validate(model)
            self.assertEqual(len(result.violations), 5)
            direct = next(v for v in result.violations if "'Direct'" in v.issue)
            entities = direct.presentation.entities
            self.assertTrue(
                any(
                    e.label == "Repository type" and e.value == "example.ItemRepository"
                    for e in entities
                )
            )
            calls = [e for e in entities if e.label == "Direct repository call"]
            self.assertEqual(len(calls), 2)
            self.assertTrue(all("repository.save" in e.value for e in calls))
            self.assertTrue(
                any(
                    "repository.save(); this.repository.save();" in s.content
                    for s in direct.presentation.sources
                )
            )
            for name in ("NamedOnly", "Lookalike"):
                finding = next(v for v in result.violations if f"'{name}'" in v.issue)
                self.assertFalse(
                    any(
                        e.label in {"Repository type", "Direct repository call"}
                        for e in finding.presentation.entities
                    )
                )
            self.assertTrue(any("heuristic" in note for note in result.notes))
            inherited = next(v for v in result.violations if "'SpringData'" in v.issue)
            self.assertTrue(
                any(
                    e.label == "Repository type" and e.value == "example.CatalogRepository"
                    for e in inherited.presentation.entities
                )
            )
            self.assertTrue(
                any(
                    e.label == "Direct repository call" and "repository.custom" in e.value
                    for e in inherited.presentation.entities
                )
            )
            standard = next(v for v in result.violations if "'DirectSpringData'" in v.issue)
            self.assertTrue(
                any(
                    e.label == "Repository type"
                    and e.value == "org.springframework.data.repository.CrudRepository"
                    for e in standard.presentation.entities
                )
            )
            self.assertTrue(
                any(
                    e.label == "Direct repository call" and "repository.findAll" in e.value
                    for e in standard.presentation.entities
                )
            )
            from orchestrator.core.results import AnalysisReport
            from orchestrator.reporting.grouping import ReportView
            from orchestrator.reporting.markdown import MarkdownReporter

            markdown = MarkdownReporter().render(AnalysisReport((result,)), ReportView.DETAILED)
            self.assertIn("example.ItemRepository", markdown)
            self.assertIn("Direct repository call", markdown)
            self.assertIn("repository.save", markdown)

    async def test_loop_calls_warn_without_claiming_traffic_or_energy(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            (target / "orders/src/main/java/Batch.java").write_text(
                'class Batch { org.springframework.web.client.RestTemplate rest; void send() {\nfor (String id : ids) {\nrest.getForObject("http://payments/items", Integer.class);\n}\nrest.getForObject("http://payments/items", Integer.class);\nfor (String id : ids) {\nrepository.getForObject(id);\n}\n} }'
            )
            result = await ChattyCallsValidator().validate(await captured_model(target))
            self.assertEqual(len(result.violations), 1)
            self.assertEqual(result.violations[0].line_number, 3)
            self.assertIn("unknown", result.violations[0].issue)
