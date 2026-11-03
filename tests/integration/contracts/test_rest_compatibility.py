"""REST regressions through real source extraction and producer contract files."""

import unittest
from io import StringIO
from typing import Any

import yaml

from orchestrator.core.communication.http import rest_facts
from orchestrator.core.discovery.services import discover_services
from orchestrator.core.java.extraction import extract_java
from orchestrator.core.java.models import JavaResponseKind
from orchestrator.core.results import AnalysisReport
from orchestrator.logical_analysis.contracts.rest_compatibility import (
    RestCompatibilityValidator,
)
from orchestrator.reporting.grouping import ReportView
from orchestrator.reporting.markdown import MarkdownReporter
from orchestrator.reporting.terminal import TextReporter
from tests.support.applications import microservices
from tests.support.ingestion import captured_model
from tests.support.paths import FIXTURES


def contract() -> dict[str, Any]:
    return yaml.safe_load((FIXTURES / "openapi/rest-server/openapi.yaml").read_text())


class RestCompatibilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_route_findings_retain_only_owned_http_and_path_annotations(self):
        with microservices() as target:
            client = target / "orders/src/main/java/PaymentsClient.java"
            (target / "payments/openapi.yaml").write_text(yaml.safe_dump(contract()))
            for mapping in ('@Path("playe/{server}")', '@Path(\n        "playe/{server}"\n    )'):
                with self.subTest(mapping=mapping):
                    client.write_text(
                        "import jakarta.ws.rs.GET;\nimport jakarta.ws.rs.Path;\n"
                        '@org.eclipse.microprofile.rest.client.inject.RegisterRestClient(baseUri="http://payments/api/v1/riot")\n'
                        "interface Client {\n"
                        '    @GET\n    @Path("other")\n'
                        "    String previous(String tag);\n"
                        + "\n" * 24
                        + "    @GET\n    "
                        + mapping
                        + "\n"
                        "    @org.eclipse.microprofile.faulttolerance.Retry(maxRetries = 4)\n"
                        "    String player(String server);\n}\n"
                    )
                    result = await RestCompatibilityValidator().validate(
                        await captured_model(target)
                    )
                    finding = next(v for v in result.violations if "playe/{server}" in v.issue)
                    self.assertEqual(finding.line_number, 32)
                    self.assertIsNotNone(finding.presentation)
                    assert finding.presentation is not None
                    sources = finding.presentation.sources
                    self.assertEqual([s.line for s in sources], [32, 33])
                    self.assertEqual(sources[0].content, "    @GET")
                    self.assertEqual(sources[1].content, "    " + mapping)
                    self.assertNotIn("previous", str(sources))
                    self.assertNotIn("@Retry", str(sources))
                    self.assertNotIn("maxRetries", str(sources))
                    self.assertNotIn("String player", str(sources))
                    for view in ReportView:
                        output = StringIO()
                        TextReporter(view=view).render(AnalysisReport((result,)), stream=output)
                        # The preceding method has its own finding; inspect this finding's retained frame.
                        for rendered in (
                            output.getvalue(),
                            MarkdownReporter().render(AnalysisReport((result,)), view),
                        ):
                            self.assertIn("playe/{server}", rendered)
                            self.assertNotIn("maxRetries", rendered)

    async def test_qualified_client_and_mapping_annotations_check_removed_routes(self):
        with microservices() as target:
            client = target / "orders/src/main/java/PaymentsClient.java"
            (target / "payments/openapi.yaml").write_text(yaml.safe_dump(contract()))
            for annotations, mapping in (
                (
                    '@org.springframework.cloud.openfeign.FeignClient(url="http://payments/api")',
                    '@GetMapping("/removed")',
                ),
                (
                    '@org.springframework.cloud.openfeign.FeignClient(url="http://payments/api")',
                    '@org.springframework.web.bind.annotation.GetMapping("/removed")',
                ),
                (
                    '@org.eclipse.microprofile.rest.client.inject.RegisterRestClient(configKey="payments") @jakarta.ws.rs.Path("/api")',
                    '@jakarta.ws.rs.GET @jakarta.ws.rs.Path("/removed")',
                ),
            ):
                with self.subTest(annotations=annotations, mapping=mapping):
                    client.write_text(
                        f"{annotations} interface Client {{ {mapping} Integer fetch(); }}"
                    )
                    calls = [
                        op for op in (await rest_facts(target)).operations if op.source == "orders"
                    ]
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(calls[0].path, "/api/removed")
                    result = await RestCompatibilityValidator().validate(
                        await captured_model(target)
                    )
                    self.assertTrue(
                        any(
                            v.file == client.relative_to(target).as_posix()
                            and "does not declare REST path /api/removed" in v.issue
                            for v in result.violations
                        )
                    )

    async def test_quarkus_base_uri_selects_host_prefix_and_configuration_override(self):
        with microservices() as target:
            client = target / "orders/src/main/java/PaymentsClient.java"
            client.write_text(
                '@org.eclipse.microprofile.rest.client.inject.RegisterRestClient(configKey="payments", baseUri="http://inventory/api") interface Client { @GET @Path("/items") Integer fetch(); }'
            )
            inventory_contract = contract()
            inventory_contract["servers"] = [{"url": "http://inventory/api"}]
            (target / "inventory/openapi.yaml").write_text(yaml.safe_dump(inventory_contract))
            (target / "payments/openapi.yaml").write_text(yaml.safe_dump(contract()))
            call = next(op for op in (await rest_facts(target)).operations if op.source == "orders")
            self.assertEqual((call.destination, call.path), ("inventory", "/api/items"))
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            self.assertFalse(
                any(v.file == client.relative_to(target).as_posix() for v in result.violations)
            )
            self.assertFalse(any(g.file == call.file for g in result.coverage))
            client.write_text(
                '@org.eclipse.microprofile.rest.client.inject.RegisterRestClient(configKey="payments", baseUri=ENDPOINT) interface Client { String ENDPOINT="http://inventory/api"; @GET @Path("/items") Integer fetch(); }'
            )
            call = next(op for op in (await rest_facts(target)).operations if op.source == "orders")
            self.assertIsNone(call.destination)
            self.assertIsNone(call.path)
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            self.assertFalse(
                any(v.file == client.relative_to(target).as_posix() for v in result.violations)
            )
            self.assertTrue(any(g.file == call.file for g in result.coverage))
            for property_name in ("url", "uri"):
                with self.subTest(property_name=property_name):
                    (target / "orders/src/main/resources/application.properties").write_text(
                        f"quarkus.rest-client.payments.{property_name}=http://payments/api\n"
                    )
                    call = next(
                        op for op in (await rest_facts(target)).operations if op.source == "orders"
                    )
                    self.assertEqual((call.destination, call.path), ("payments", "/api/items"))
                    result = await RestCompatibilityValidator().validate(
                        await captured_model(target)
                    )
                    self.assertFalse(
                        any(
                            v.file == client.relative_to(target).as_posix()
                            for v in result.violations
                        )
                    )
                    self.assertFalse(any(g.file == call.file for g in result.coverage))

    async def test_mapping_uri_queries_supply_names_and_templates_retain_gaps(self):
        with microservices() as target:
            client = target / "orders/src/main/java/PaymentsClient.java"
            spec = contract()
            spec["paths"]["/items"]["get"]["parameters"] = [
                {
                    "in": "query",
                    "name": "filter",
                    "required": True,
                    "allowEmptyValue": True,
                    "schema": {"type": "string"},
                }
            ]
            (target / "payments/openapi.yaml").write_text(yaml.safe_dump(spec))
            for query, known in (
                ("filter=active", True),
                ("filter=", True),
                ("filter={filter}", False),
            ):
                with self.subTest(query=query):
                    client.write_text(
                        '@org.springframework.cloud.openfeign.FeignClient(url="http://payments/api") interface Client { '
                        + f'@GetMapping(value="/items?{query}", params="page=1") Integer fetch(@org.springframework.web.bind.annotation.RequestParam("sort") String sort); }}'
                    )
                    call = next(
                        op for op in (await rest_facts(target)).operations if op.source == "orders"
                    )
                    self.assertEqual(call.path, "/api/items")
                    self.assertEqual(call.query_known, known)
                    self.assertIn("page", call.query_parameters)
                    self.assertIn("sort", call.query_parameters)
                    self.assertEqual("filter" in call.query_parameters, known)
                    result = await RestCompatibilityValidator().validate(
                        await captured_model(target)
                    )
                    self.assertFalse(
                        any(
                            v.file == client.relative_to(target).as_posix()
                            for v in result.violations
                        )
                    )
                    self.assertEqual(any(g.file == call.file for g in result.coverage), not known)

    async def test_dynamic_class_argument_does_not_use_enclosing_return_type(self):
        with microservices() as target:
            client = target / "orders/src/main/java/PaymentsClient.java"
            client.write_text("""
interface Fetcher { Integer fetch(); }
record Item(Integer count) {}
class Client implements Fetcher {
    org.springframework.web.client.RestTemplate rest;
    Class<Item> itemClass = Item.class;
    @Override public Integer fetch() {
        Item item = rest.getForObject("http://payments/api/items", itemClass);
        return 1;
    }
}
""")
            spec = contract()
            spec["paths"]["/items"]["get"]["responses"]["200"]["content"]["application/json"][
                "schema"
            ] = {"type": "object", "properties": {"count": {"type": "integer"}}}
            (target / "payments/openapi.yaml").write_text(yaml.safe_dump(spec))
            facts = await extract_java(target, discover_services(target))
            self.assertTrue(
                any(
                    r.kind is JavaResponseKind.DECLARATION and r.type == "java.lang.Integer"
                    for r in facts.responses
                )
            )
            call = next(op for op in (await rest_facts(target)).operations if op.source == "orders")
            self.assertIs(call.response_kind, JavaResponseKind.CALL)
            self.assertIsNone(call.response_type)
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            self.assertFalse(
                any(v.file == client.relative_to(target).as_posix() for v in result.violations)
            )
            self.assertTrue(
                any(g.file == call.file and "Class argument" in g.detail for g in result.coverage)
            )
            # A literal ClassExpr still receives its call type, independent of fetch().
            client.write_text(client.read_text().replace("itemClass);", "Integer.class);"))
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            self.assertTrue(
                any(
                    v.file == client.relative_to(target).as_posix()
                    and "incompatible with consumer java.lang.Integer" in v.issue
                    for v in result.violations
                )
            )

    async def test_extended_and_generic_clients_check_direct_missing_routes(self):
        with microservices() as target:
            client = target / "orders/src/main/java/PaymentsClient.java"
            (target / "payments/openapi.yaml").write_text(yaml.safe_dump(contract()))
            for annotations, mapping in (
                (
                    '@org.springframework.cloud.openfeign.FeignClient(url="http://payments/api")',
                    '@GetMapping("/removed")',
                ),
                (
                    '@org.eclipse.microprofile.rest.client.inject.RegisterRestClient(configKey="payments") @Path("/api")',
                    '@GET @Path("/removed")',
                ),
            ):
                for header in (
                    "Client extends Parent",
                    "Client<T>",
                    "Client<T extends java.lang.Number>",
                    "Client<T> extends Parent<T>",
                ):
                    with self.subTest(annotations=annotations, header=header):
                        client.write_text(
                            f"interface Parent<T> {{}}\n{annotations} interface {header} "
                            f"{{ {mapping} Integer fetch(); }}"
                        )
                        extraction = await rest_facts(target)
                        calls = [op for op in extraction.operations if op.source == "orders"]
                        self.assertEqual(len(calls), 1)
                        self.assertEqual(calls[0].path, "/api/removed")
                        self.assertEqual(
                            any(
                                g.file == calls[0].file and "Inherited client methods" in g.detail
                                for g in extraction.coverage
                            ),
                            "extends Parent" in header,
                        )
                        result = await RestCompatibilityValidator().validate(
                            await captured_model(target)
                        )
                        self.assertTrue(
                            any(
                                v.file == client.relative_to(target).as_posix()
                                and "does not declare REST path /api/removed" in v.issue
                                for v in result.violations
                            )
                        )

    async def test_explicit_feign_url_expressions_do_not_fall_back_to_name(self):
        with microservices() as target:
            client = target / "orders/src/main/java/PaymentsClient.java"
            (target / "payments/openapi.yaml").write_text(yaml.safe_dump(contract()))
            for expression in (
                "ENDPOINT",
                '"http://payments" + SUFFIX',
                '"http://payments" + "/api"',
            ):
                with self.subTest(expression=expression):
                    client.write_text(
                        f'@org.springframework.cloud.openfeign.FeignClient(name="payments", url={expression}) interface Client {{ '
                        'String ENDPOINT="http://inventory/api"; String SUFFIX="/api"; '
                        '@GetMapping("/items") Integer items(); }'
                    )
                    extraction = await rest_facts(target)
                    call = next(op for op in extraction.operations if op.source == "orders")
                    self.assertIsNone(call.destination)
                    self.assertIsNone(call.path)
                    self.assertTrue(
                        any(
                            g.file == call.file and "URL is not a complete literal" in g.detail
                            for g in extraction.coverage
                        )
                    )
                    result = await RestCompatibilityValidator().validate(
                        await captured_model(target)
                    )
                    self.assertFalse(
                        any(
                            v.file == client.relative_to(target).as_posix()
                            for v in result.violations
                        )
                    )
                    self.assertTrue(
                        any(
                            g.file == call.file and "could not be resolved statically" in g.detail
                            for g in result.coverage
                        )
                    )
            # A complete explicit URL takes precedence over a different client name.
            client.write_text(
                '@org.springframework.cloud.openfeign.FeignClient(name="inventory", url="http://payments/api") interface Client { '
                '@GetMapping("/items") Integer items(); }'
            )
            call = next(op for op in (await rest_facts(target)).operations if op.source == "orders")
            self.assertEqual((call.destination, call.path), ("payments", "/api/items"))
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            self.assertFalse(
                any(v.file == client.relative_to(target).as_posix() for v in result.violations)
            )
            self.assertFalse(any(g.file == call.file for g in result.coverage))

    async def test_checked_exceptions_preserve_feign_and_quarkus_route_checks(self):
        with microservices() as target:
            client = target / "orders/src/main/java/PaymentsClient.java"
            (target / "payments/openapi.yaml").write_text(yaml.safe_dump(contract()))
            for annotations, mapping in (
                (
                    '@org.springframework.cloud.openfeign.FeignClient(url="http://payments/api")',
                    '@GetMapping("/removed")',
                ),
                (
                    '@org.eclipse.microprofile.rest.client.inject.RegisterRestClient(configKey="payments") @Path("/api")',
                    '@GET @Path("/removed")',
                ),
            ):
                for exceptions in (
                    "java.io.IOException",
                    "java.io.IOException,\njava.sql.SQLException",
                ):
                    with self.subTest(annotations=annotations, exceptions=exceptions):
                        client.write_text(
                            f"{annotations} interface Client {{ {mapping} "
                            f"Integer fetch() throws {exceptions}; }}"
                        )
                        extraction = await rest_facts(target)
                        calls = [op for op in extraction.operations if op.source == "orders"]
                        self.assertEqual(len(calls), 1)
                        self.assertEqual(calls[0].path, "/api/removed")
                        self.assertFalse(any(g.file == calls[0].file for g in extraction.coverage))
                        result = await RestCompatibilityValidator().validate(
                            await captured_model(target)
                        )
                        self.assertTrue(
                            any(
                                v.file == client.relative_to(target).as_posix()
                                and "does not declare REST path /api/removed" in v.issue
                                for v in result.violations
                            )
                        )

    async def test_resttemplate_uri_variables_retain_path_uncertainty(self):
        with microservices() as target:
            client = target / "orders/src/main/java/PaymentsClient.java"
            (target / "payments/openapi.yaml").write_text(yaml.safe_dump(contract()))
            for variables in ('"items"', 'java.util.Map.of("resource", "items")', "resource"):
                with self.subTest(variables=variables):
                    client.write_text(
                        "class Client { org.springframework.web.client.RestTemplate rest; void call() { rest.getForObject("
                        f'"http://payments/api/{{resource}}", Integer.class, {variables}); }} }}'
                    )
                    extraction = await rest_facts(target)
                    call = next(op for op in extraction.operations if op.source == "orders")
                    self.assertIsNone(call.path)
                    self.assertFalse(call.query_known)
                    self.assertTrue(
                        any(
                            g.file == call.file and "URI template substitutions" in g.detail
                            for g in extraction.coverage
                        )
                    )
                    result = await RestCompatibilityValidator().validate(
                        await captured_model(target)
                    )
                    self.assertFalse(
                        any(
                            v.file == client.relative_to(target).as_posix()
                            for v in result.violations
                        )
                    )
                    self.assertTrue(
                        any(
                            g.file == call.file and "path could not be resolved" in g.detail
                            for g in result.coverage
                        )
                    )

    async def test_unrelated_class_and_method_paths_do_not_prefix_selected_client(self):
        with microservices() as target:
            client = target / "orders/src/main/java/PaymentsClient.java"
            spec = contract()
            spec["servers"] = [{"url": "http://payments"}]
            spec["paths"]["/client/items"] = spec["paths"]["/items"]
            (target / "payments/openapi.yaml").write_text(yaml.safe_dump(spec))
            for preceding, annotations, mapping, expected in (
                (
                    '@Path("/admin") class Other {}',
                    '@org.eclipse.microprofile.rest.client.inject.RegisterRestClient(configKey="payments")',
                    '@GET @Path("/items")',
                    "/items",
                ),
                (
                    '@RequestMapping("/admin") class Other {}',
                    '@org.springframework.cloud.openfeign.FeignClient(name="payments")',
                    '@GetMapping("/items")',
                    "/items",
                ),
                (
                    'class Other { @Path("/admin") void example() {} }',
                    '@Path("/client") @org.eclipse.microprofile.rest.client.inject.RegisterRestClient(configKey="payments")',
                    '@GET @Path("/items")',
                    "/client/items",
                ),
                (
                    'class Other { @RequestMapping("/admin") void example() {} }',
                    '@RequestMapping("/client") @org.springframework.cloud.openfeign.FeignClient(name="payments")',
                    '@GetMapping("/items")',
                    "/client/items",
                ),
            ):
                with self.subTest(preceding=preceding, annotations=annotations):
                    client.write_text(
                        f"{preceding}\n{annotations} public interface Client {{ {mapping} Integer items(); }}"
                    )
                    extraction = await rest_facts(target)
                    call = next(op for op in extraction.operations if op.source == "orders")
                    self.assertEqual(call.path, expected)
                    self.assertFalse(any(g.file == call.file for g in extraction.coverage))
                    result = await RestCompatibilityValidator().validate(
                        await captured_model(target)
                    )
                    self.assertFalse(
                        any(
                            v.file == client.relative_to(target).as_posix()
                            for v in result.violations
                        )
                    )
                    self.assertFalse(any(g.file == call.file for g in result.coverage))

    async def test_nonliteral_client_prefixes_remain_unresolved(self):
        with microservices() as target:
            client = target / "orders/src/main/java/PaymentsClient.java"
            spec = contract()
            spec["servers"] = [{"url": "http://payments"}]
            spec["paths"]["/api/items"] = spec["paths"].pop("/items")
            path = target / "payments/openapi.yaml"
            for extra_path in (False, True):
                if extra_path:
                    spec["paths"]["/items"] = spec["paths"]["/api/items"]
                path.write_text(yaml.safe_dump(spec))
                for annotations, mapping in (
                    (
                        '@org.springframework.cloud.openfeign.FeignClient(name="payments", path=API_PREFIX)',
                        '@GetMapping("/items")',
                    ),
                    (
                        '@org.springframework.cloud.openfeign.FeignClient(name="payments", path="/api" + SUFFIX)',
                        '@GetMapping("/items")',
                    ),
                    (
                        '@org.springframework.cloud.openfeign.FeignClient(name="payments") @RequestMapping(API_PREFIX)',
                        '@GetMapping("/items")',
                    ),
                    (
                        '@org.springframework.cloud.openfeign.FeignClient(name="payments") @RequestMapping(path=API_PREFIX)',
                        '@GetMapping("/items")',
                    ),
                    (
                        '@org.springframework.cloud.openfeign.FeignClient(name="payments", path="/api") @RequestMapping(API_PREFIX)',
                        '@GetMapping("/items")',
                    ),
                    (
                        '@org.eclipse.microprofile.rest.client.inject.RegisterRestClient(configKey="payments") @Path(API_PREFIX)',
                        '@GET @Path("/items")',
                    ),
                ):
                    with self.subTest(annotations=annotations, extra_path=extra_path):
                        client.write_text(
                            f'{annotations} interface Client {{ String API_PREFIX="/api"; '
                            f'String SUFFIX=""; {mapping} Integer items(); }}'
                        )
                        extraction = await rest_facts(target)
                        call = next(op for op in extraction.operations if op.source == "orders")
                        self.assertIsNone(call.path)
                        self.assertTrue(
                            any(
                                g.file == call.file and "path is unresolved" in g.detail
                                for g in extraction.coverage
                            )
                        )
                        result = await RestCompatibilityValidator().validate(
                            await captured_model(target)
                        )
                        self.assertFalse(
                            any(
                                v.file == client.relative_to(target).as_posix()
                                for v in result.violations
                            )
                        )
                        self.assertTrue(
                            any(
                                g.file == call.file and "path could not be resolved" in g.detail
                                for g in result.coverage
                            )
                        )

    async def test_fixed_feign_mapping_queries_satisfy_required_parameter(self):
        with microservices() as target:
            client = target / "orders/src/main/java/PaymentsClient.java"
            spec = contract()
            spec["paths"]["/items"]["get"]["parameters"] = [
                {"in": "query", "name": "filter", "required": True, "schema": {"type": "string"}}
            ]
            (target / "payments/openapi.yaml").write_text(yaml.safe_dump(spec))
            for mapping in (
                'value="/items", params="filter=active"',
                'value="/items", params={"other=a,b", "filter=active"}',
            ):
                with self.subTest(mapping=mapping):
                    client.write_text(
                        '@org.springframework.cloud.openfeign.FeignClient(url="http://payments/api") interface Client { '
                        f"@GetMapping({mapping}) Integer items(); }}"
                    )
                    call = next(
                        op for op in (await rest_facts(target)).operations if op.source == "orders"
                    )
                    self.assertIn("filter", call.query_parameters)
                    self.assertTrue(call.query_known)
                    result = await RestCompatibilityValidator().validate(
                        await captured_model(target)
                    )
                    self.assertFalse(
                        any(
                            v.file == client.relative_to(target).as_posix()
                            for v in result.violations
                        )
                    )
                    self.assertFalse(any(g.file == call.file for g in result.coverage))

    async def test_unmodeled_query_maps_and_beans_retain_coverage(self):
        with microservices() as target:
            client = target / "orders/src/main/java/PaymentsClient.java"
            spec = contract()
            spec["paths"]["/items"]["get"]["parameters"] = [
                {"in": "query", "name": "filter", "required": True, "schema": {"type": "string"}}
            ]
            path = target / "payments/openapi.yaml"
            path.write_text(yaml.safe_dump(spec))
            for annotation in ("SpringQueryMap", "feign.QueryMap", "BeanParam", "ModelAttribute"):
                with self.subTest(annotation=annotation):
                    client.write_text(
                        '@org.springframework.cloud.openfeign.FeignClient(url="http://payments/api") interface Client { '
                        '@GetMapping("/items") Integer items('
                        f"@{annotation} java.util.Map<String, Object> query); }}"
                    )
                    call = next(
                        op for op in (await rest_facts(target)).operations if op.source == "orders"
                    )
                    self.assertEqual(call.query_parameters, ())
                    self.assertFalse(call.query_known)
                    result = await RestCompatibilityValidator().validate(
                        await captured_model(target)
                    )
                    self.assertFalse(
                        any(
                            v.file == client.relative_to(target).as_posix()
                            for v in result.violations
                        )
                    )
                    self.assertTrue(
                        any(
                            g.file == call.file
                            and "whether required query parameter filter" in g.detail
                            for g in result.coverage
                        )
                    )
            # Unknown query sources remain partial even without required parameters.
            del spec["paths"]["/items"]["get"]["parameters"]
            path.write_text(yaml.safe_dump(spec))
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            self.assertTrue(
                any(
                    g.file == call.file and "query sources are not fully modeled" in g.detail
                    for g in result.coverage
                )
            )

    async def test_required_empty_query_parameter_is_supplied(self):
        with microservices() as target:
            client = target / "orders/src/main/java/PaymentsClient.java"
            client.write_text(
                'class Client { org.springframework.web.client.RestTemplate rest; void call() { rest.getForObject("http://payments/api/items?filter=", Integer.class); } }'
            )
            spec = contract()
            spec["paths"]["/items"]["get"]["parameters"] = [
                {
                    "in": "query",
                    "name": "filter",
                    "required": True,
                    "allowEmptyValue": True,
                    "schema": {"type": "string"},
                }
            ]
            path = target / "payments/openapi.yaml"
            path.write_text(yaml.safe_dump(spec))
            call = next(op for op in (await rest_facts(target)).operations if op.source == "orders")
            self.assertEqual(call.query_parameters, ("filter",))
            self.assertTrue(call.query_known)
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            self.assertFalse(
                any(v.file == client.relative_to(target).as_posix() for v in result.violations)
            )
            self.assertFalse(any(g.file == call.file for g in result.coverage))
            client.write_text(client.read_text().replace("?filter=", ""))
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            self.assertTrue(
                any("requires query parameter filter" in v.issue for v in result.violations)
            )

    async def test_server_prefix_overrides_and_multiple_resolved_bases(self):
        with microservices() as target:
            client = target / "orders/src/main/java/PaymentsClient.java"
            path = target / "payments/openapi.yaml"
            for level, url, consumer in (
                ("root", "http://payments/api", "/api/items"),
                ("path", "http://payments/path", "/path/items"),
                ("operation", "http://payments/operation", "/operation/items"),
                ("multiple", "http://payments/second", "/second/items"),
            ):
                with self.subTest(level=level):
                    spec = contract()
                    item = spec["paths"]["/items"]
                    if level == "path":
                        item["servers"] = [{"url": url}]
                    elif level == "operation":
                        item["servers"] = [{"url": "http://payments/path"}]
                        item["get"]["servers"] = [{"url": url}]
                    elif level == "multiple":
                        spec["servers"].append({"url": url})
                    client.write_text(
                        f'class Client {{ org.springframework.web.client.RestTemplate rest; void call() {{ rest.getForObject("http://payments{consumer}", Integer.class); }} }}'
                    )
                    path.write_text(yaml.safe_dump(spec))
                    result = await RestCompatibilityValidator().validate(
                        await captured_model(target)
                    )
                    self.assertFalse(
                        any(
                            v.file == client.relative_to(target).as_posix()
                            for v in result.violations
                        )
                    )
                    self.assertFalse(
                        any(g.file.endswith("PaymentsClient.java") for g in result.coverage)
                    )
            # A resolved base still allows definite missing-path/method findings.
            spec = contract()
            spec["paths"]["/items"]["post"] = spec["paths"]["/items"].pop("get")
            client.write_text(
                'class Client { org.springframework.web.client.RestTemplate rest; void call() { rest.getForObject("http://payments/api/items", Integer.class); } }'
            )
            path.write_text(yaml.safe_dump(spec))
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            self.assertTrue(
                any("does not declare GET /api/items" in v.issue for v in result.violations)
            )

    async def test_unresolved_server_alternative_is_uncovered_not_absent(self):
        with microservices() as target:
            client = target / "orders/src/main/java/PaymentsClient.java"
            client.write_text(
                'class Client { org.springframework.web.client.RestTemplate rest; void call() { rest.getForObject("http://payments/custom/items", Integer.class); } }'
            )
            spec = contract()
            spec["servers"].append(
                {"url": "http://payments/{base}", "variables": {"base": {"default": "api"}}}
            )
            (target / "payments/openapi.yaml").write_text(yaml.safe_dump(spec))
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            self.assertFalse(
                any(v.file == client.relative_to(target).as_posix() for v in result.violations)
            )
            self.assertTrue(
                any(
                    g.file.endswith("PaymentsClient.java") and "server base URL" in g.detail
                    for g in result.coverage
                )
            )

    async def test_each_success_status_and_unresolved_media_are_checked(self):
        with microservices() as target:
            client = target / "orders/src/main/java/PaymentsClient.java"
            client.write_text(
                'class Client { org.springframework.web.client.RestTemplate rest; void call() { rest.getForObject("http://payments/api/items", Integer.class); } }'
            )
            spec = contract()
            responses = spec["paths"]["/items"]["get"]["responses"]
            responses["202"] = {
                "description": "Accepted",
                "content": {"application/json": {"schema": {"type": "object"}}},
            }
            responses["206"] = {"$ref": "#/components/responses/Missing"}
            path = target / "payments/openapi.yaml"
            path.write_text(yaml.safe_dump(spec))
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            findings = [
                v for v in result.violations if v.file == client.relative_to(target).as_posix()
            ]
            self.assertEqual(len(findings), 1)
            self.assertIn("success response 202", findings[0].issue)
            comparison = findings[0].presentation.response
            self.assertEqual(
                (comparison.status, comparison.media, comparison.producer_type),
                ("202", "application/json", "object"),
            )
            self.assertTrue(
                any("206" in g.detail and "unresolved" in g.detail for g in result.coverage)
            )
            # A compatible representation cannot prove selection of JSON over XML.
            responses["202"]["content"]["application/xml"] = {"schema": {"type": "integer"}}
            path.write_text(yaml.safe_dump(spec))
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            self.assertFalse(
                any(v.file == client.relative_to(target).as_posix() for v in result.violations)
            )
            self.assertTrue(
                any("202 media selection is unknown" in g.detail for g in result.coverage)
            )
            responses["200"]["content"]["application/json"]["schema"] = {
                "$ref": "#/components/schemas/Missing"
            }
            path.write_text(yaml.safe_dump(spec))
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            self.assertTrue(
                any(
                    "200 (application/json) schema is unresolved" in g.detail
                    for g in result.coverage
                )
            )
