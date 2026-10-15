"""Bounded REST argument extraction keeps calls or explicit coverage evidence."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from orchestrator.core.communication.http import rest_facts
from orchestrator.core.coverage import CoverageReason
from tests.support.applications import microservices


class RestExtractionTests(unittest.IsolatedAsyncioTestCase):
    async def test_literal_client_requires_unambiguous_framework_identity(self):
        with microservices() as target:
            client = target / "orders/src/main/java/PaymentsClient.java"
            for prefix, annotation, supported in (
                ("", "FeignClient", False),
                ("import org.springframework.cloud.openfeign.FeignClient;", "FeignClient", True),
                ("import example.FeignClient;", "FeignClient", False),
                (
                    "import example.FeignClient; import org.springframework.cloud.openfeign.FeignClient;",
                    "FeignClient",
                    False,
                ),
                (
                    "import org.springframework.cloud.openfeign.FeignClient; @interface FeignClient {}",
                    "FeignClient",
                    False,
                ),
                ("", "org.springframework.cloud.openfeign.FeignClient", True),
                ("", "example.FeignClient", False),
            ):
                with self.subTest(prefix=prefix, annotation=annotation):
                    client.write_text(
                        f'{prefix}\n@{annotation}(name="payments") interface Client {{ @GetMapping("/items") Integer fetch(); }}'
                    )
                    rest = await rest_facts(target)
                    self.assertEqual(bool(rest.clients), supported)
                    self.assertEqual(
                        any(op.source == "orders" for op in rest.operations), supported
                    )
                    if not supported:
                        self.assertTrue(any("qualified" in gap.detail for gap in rest.coverage))

    async def test_recognized_non_interface_client_has_annotation_coverage(self):
        with microservices() as target:
            client = target / "orders/src/main/java/PaymentsClient.java"
            client.write_text(
                '\n@org.springframework.cloud.openfeign.FeignClient(name="payments") class Unsupported {}\n'
            )
            extraction = await rest_facts(target)
            self.assertFalse(any(op.source == "orders" for op in extraction.operations))
            gaps = [g for g in extraction.coverage if g.file.endswith("PaymentsClient.java")]
            self.assertEqual(len(gaps), 1)
            self.assertIs(gaps[0].reason, CoverageReason.UNSUPPORTED_SOURCE)
            self.assertEqual(gaps[0].line, 2)
            self.assertIn("not on an interface", gaps[0].detail)

    async def test_documentation_strings_and_text_blocks_emit_no_rest_evidence(self):
        with TemporaryDirectory(prefix="maze-rest-literals-") as directory:
            target = Path(directory)
            source = target / "src/Documentation.java"
            source.parent.mkdir()
            source.write_text(r'''
class Documentation {
    String example = """
        @org.springframework.cloud.openfeign.FeignClient(name="payments") interface Example {
            @GetMapping("/removed") Integer call();
        }
        @org.eclipse.microprofile.rest.client.inject.RegisterRestClient(configKey="payments") interface Other {}
        // URLs and comment markers are literal documentation here:
        rest.getForObject("http://payments/removed", Integer.class);
        client.retrieve(); /* example */
        """;
    String ordinary = "@org.springframework.cloud.openfeign.FeignClient(name=\"payments\") interface Fake { @GetMapping(\"/removed\") Integer call(); }";
}
''')
            extraction = await rest_facts(target)
            self.assertEqual(extraction.operations, ())
            self.assertEqual(extraction.coverage, ())

    async def test_real_client_arguments_survive_masking_with_text_blocks_nearby(self):
        with microservices() as target:
            client = target / "orders/src/main/java/PaymentsClient.java"
            client.write_text('''
class Documentation {
    String example = """
        @org.springframework.cloud.openfeign.FeignClient(name="inventory") @RequestMapping("/wrong") interface Fake {}
        """;
}
@org.springframework.cloud.openfeign.FeignClient(name="payments", path="/api") interface Client {
    String example = """
        } @org.springframework.cloud.openfeign.FeignClient(name="inventory") interface Fake {
            @GetMapping("/removed") Integer call(); }
        """;
    @GetMapping(value="/items", params="filter=active") Integer call();
}
class MoreDocumentation {
    String example = """
        @org.springframework.cloud.openfeign.FeignClient(name="inventory") interface Fake {}
        """;
}
''')
            extraction = await rest_facts(target)
            calls = [op for op in extraction.operations if op.file.endswith("PaymentsClient.java")]
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0].destination, "payments")
            self.assertEqual(calls[0].path, "/api/items")
            self.assertEqual(calls[0].query_parameters, ("filter",))
            self.assertFalse(any(g.file == calls[0].file for g in extraction.coverage))

    async def test_fixed_and_unresolved_mapping_conditions_preserve_query_evidence(self):
        with microservices() as target:
            client = target / "orders/src/main/java/PaymentsClient.java"
            for mapping, expected, known in (
                ('params={"filter=active", "page="}', ("filter", "page"), True),
                ('params={"!filter", "page!=1"}', (), True),
                ('params={"filter=active", UNKNOWN}', ("filter",), False),
                ('params="${query.name}=active"', (), False),
                ('params="filter"', (), False),
            ):
                with self.subTest(mapping=mapping):
                    client.write_text(
                        '@org.springframework.cloud.openfeign.FeignClient(name="payments") interface Client { '
                        f'@GetMapping(value="/items", {mapping}) Integer items(); }}'
                    )
                    extraction = await rest_facts(target)
                    call = next(op for op in extraction.operations if op.source == "orders")
                    self.assertEqual(call.query_parameters, expected)
                    self.assertEqual(call.query_known, known)
                    self.assertEqual(
                        any(g.file == call.file for g in extraction.coverage), not known
                    )

    async def test_multiline_nested_arguments_and_quoted_method_names(self):
        with microservices() as target:
            (target / "orders/src/main/java/PaymentsClient.java").write_text("""
class Client {
  org.springframework.web.client.RestTemplate rest;
  void call() {
    rest.postForObject(
        "http://payments/items?filter=",
        makeBody("a,b)", nested(1, 2)),
        java.lang.Integer.class);
    String example = "rest.getForObject(";
  }
}
""")
            extraction = await rest_facts(target)
            calls = [call for call in extraction.operations if call.source == "orders"]
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0].method, "POST")
            self.assertEqual(calls[0].path, "/items")
            self.assertEqual(calls[0].response_type, "java.lang.Integer")
            self.assertEqual(calls[0].query_parameters, ("filter",))

    async def test_recognized_unparseable_call_has_explicit_coverage(self):
        with microservices() as target:
            (target / "orders/src/main/java/PaymentsClient.java").write_text("""
class Client { void call() {
  rest.getForObject("http://payments/items");
  rest.getForEntity("http://payments/items", broken(;
} }
""")
            extraction = await rest_facts(target)
            self.assertFalse(any(call.source == "orders" for call in extraction.operations))
            gaps = [gap for gap in extraction.coverage if gap.file.startswith("orders/")]
            self.assertEqual(len(gaps), 1)
            self.assertTrue(all(gap.reason is CoverageReason.UNSUPPORTED for gap in gaps))
            self.assertIn("could not parse source", gaps[0].detail)
