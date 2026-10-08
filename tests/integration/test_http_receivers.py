"""Receiver evidence prevents local helpers and shadowing from inventing HTTP calls."""

import os
import unittest
from unittest.mock import patch

from orchestrator.core.coverage import CoverageReason
from orchestrator.core.java_facts import extract_java
from orchestrator.core.rest import extract_rest, rest_facts, with_java_facts
from orchestrator.core.services import discover_services
from orchestrator.logical_analysis.contract_analysis.rest_compatibility import (
    RestCompatibilityValidator,
)
from orchestrator.logical_analysis.graph_analysis.base_graph import GraphAnalysisValidator
from orchestrator.pipeline import PreparedAnalysis, prepare
from tests.support import microservices, tool_environment


class HttpReceiverTests(unittest.IsolatedAsyncioTestCase):
    async def test_helpers_shadowing_and_unresolved_receivers_do_not_invent_bindings(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            path = target / "orders/src/main/java/Receivers.java"
            path.write_text("""
                class Helper {
                    Integer getForObject(String key, Class<Integer> type) { return 1; }
                }
                class Receivers {
                    org.springframework.web.client.RestTemplate rest;
                    Helper helper;
                    void mixed() { helper.getForObject("http://payments/removed", Integer.class); rest.getForObject("http://payments/items", Integer.class); }
                    void parameter(Helper rest) { rest.getForObject("http://payments/removed", Integer.class); }
                    void local() { Helper rest = new Helper(); rest.getForObject("http://payments/removed", Integer.class); }
                    void field(Helper rest) { this.rest.getForObject("http://payments/items", Integer.class); }
                    void inferred() { var client = factory(); client.getForObject("http://payments/removed", Integer.class); }
                    void unknown() { factory().getForObject("http://payments/removed", Integer.class); }
                }
            """)
            (target / "payments/openapi.yaml").write_text("""
openapi: 3.0.3
info: {title: Payments, version: 1.0.0}
paths:
  /items:
    get:
      responses:
        '200':
          description: OK
          content:
            application/json:
              schema: {type: integer}
""")
            facts = await rest_facts(target)
            operations = [op for op in facts.operations if op.file.endswith("Receivers.java")]
            self.assertEqual(
                [(op.destination, op.path) for op in operations],
                [("payments", "/items"), ("payments", "/items"), (None, None), (None, None)],
            )
            result = await RestCompatibilityValidator().validate(target)
            self.assertFalse(result.errors)
            self.assertTrue(
                any(
                    c.reason is CoverageReason.UNSUPPORTED and "receiver" in c.detail
                    for c in result.coverage
                )
            )
            graph = await GraphAnalysisValidator.get_graph(target)
            calls = [call for call in graph.graph["calls"] if call.file.name == path.name]
            self.assertEqual(
                [call.destination for call in calls], ["payments", "payments", None, None]
            )

    async def test_known_helpers_leave_no_candidate_coverage(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            for source in target.rglob("*.java"):
                source.unlink()
            path = target / "orders/src/main/java/LocalOnly.java"
            path.write_text("""
                class Helper {
                    Integer exchange(String url) { return 1; }
                    Integer getForObject(String url, Class<Integer> type) { return 1; }
                }
                class LocalOnly {
                    Helper helper; Class<Integer> dynamic;
                    void call() { helper.exchange("http://payments/items"); helper.getForObject("http://payments/{id}", dynamic); }
                }
            """)
            raw = extract_rest(target)
            self.assertEqual(len(raw.coverage), 3)
            self.assertTrue(all(issue.column > 0 and issue.call_name for issue in raw.coverage))
            facts = await rest_facts(target)
            self.assertFalse(facts.operations)
            self.assertFalse(facts.clients)
            self.assertFalse(facts.coverage)
            result = await RestCompatibilityValidator().validate(target)
            self.assertFalse(result.coverage)
            self.assertFalse(result.violations)
            graph = await GraphAnalysisValidator.get_graph(target)
            self.assertFalse(graph.graph["coverage"])
            self.assertFalse(graph.graph["calls"])

    async def test_same_line_helpers_do_not_remove_real_or_unknown_call_coverage(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            path = target / "orders/src/main/java/Mixed.java"
            path.write_text("""
                class Helper { Integer exchange(String url) { return 1; } Integer getForObject(String url, Class<Integer> type) { return 1; } }
                class Mixed {
                    Helper helper; org.springframework.web.client.RestTemplate rest; UnknownClient unknown; Class<Integer> dynamic;
                    void call() { helper.exchange("http://payments/items"); rest.exchange("http://payments/items", GET, null, Integer.class); unknown.exchange("http://payments/items"); helper.getForObject("http://payments/{id}", dynamic); rest.getForObject("http://payments/{id}", dynamic); }
                }
            """)
            java = await extract_java(target, discover_services(target))
            raw = extract_rest(target)
            normalized = with_java_facts(raw, java)
            issues = [issue for issue in normalized.coverage if issue.file.endswith(path.name)]
            self.assertEqual(len(issues), 4)
            self.assertEqual(sum(issue.call_name == "exchange" for issue in issues), 2)
            self.assertEqual(sum(issue.call_name == "getForObject" for issue in issues), 2)
            self.assertEqual(with_java_facts(normalized, java).coverage, normalized.coverage)
            prepared = await prepare(target)
            artifact = target.parent / "prepared.json"
            prepared.save(artifact)
            restored = PreparedAnalysis.load(artifact, target)
            self.assertEqual(restored.model.rest.coverage, prepared.model.rest.coverage)
            self.assertEqual(restored.model.coverage, prepared.model.coverage)

    async def test_receiver_ancestry_uses_the_declarations_own_source(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            directory = target / "orders/src/main/java"
            (directory / "CustomRestTemplate.java").write_text("""
                import org.springframework.web.client.RestTemplate;
                class CustomRestTemplate extends RestTemplate {}
            """)
            (directory / "UnresolvedTemplate.java").write_text(
                "class UnresolvedTemplate extends MissingDependency {}"
            )
            (directory / "SeparateCaller.java").write_text("""
                class SeparateCaller {
                    CustomRestTemplate supported; UnresolvedTemplate unresolved;
                    void call() { supported.getForObject("http://payments/items", Integer.class); unresolved.getForObject("http://payments/items", Integer.class); }
                }
            """)
            facts = await rest_facts(target)
            calls = [op for op in facts.operations if op.file.endswith("SeparateCaller.java")]
            self.assertEqual(
                [(op.destination, op.path) for op in calls], [("payments", "/items"), (None, None)]
            )
            self.assertTrue(
                any(
                    "receiver" in issue.detail
                    for issue in facts.coverage
                    if issue.file.endswith("SeparateCaller.java")
                )
            )
            graph = await GraphAnalysisValidator.get_graph(target)
            calls = [
                call for call in graph.graph["calls"] if call.file.name == "SeparateCaller.java"
            ]
            self.assertEqual([call.destination for call in calls], ["payments", None])

    async def test_unresolved_simple_names_require_affirmative_spring_provenance(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            directory = target / "orders/src/main/java"
            for name, imports in {
                "Wildcard": "import com.example.helpers.*;",
                "ExplicitHelper": "import com.example.helpers.RestTemplate;",
                "NoImport": "",
                "Spring": "import org.springframework.web.client.RestTemplate;",
                "SpringWildcard": "import org.springframework.web.client.*;",
                "ConflictingWildcards": "import org.springframework.web.client.*; import com.example.helpers.*;",
            }.items():
                (directory / f"{name}.java").write_text(
                    imports
                    + f'class {name} {{ RestTemplate client; void call() {{ client.getForObject("http://payments/items", Integer.class); }} }}'
                )
            facts = await rest_facts(target)
            for name in ("Wildcard", "ExplicitHelper", "NoImport", "ConflictingWildcards"):
                call = next(
                    op for op in facts.operations if op.file.rsplit("/", 1)[-1] == f"{name}.java"
                )
                self.assertIsNone(call.destination)
                self.assertIsNone(call.path)
                self.assertTrue(
                    any(
                        "receiver" in issue.detail and issue.file == call.file
                        for issue in facts.coverage
                    )
                )
            for name in ("Spring", "SpringWildcard"):
                call = next(
                    op for op in facts.operations if op.file.rsplit("/", 1)[-1] == f"{name}.java"
                )
                self.assertEqual((call.destination, call.path), ("payments", "/items"))
            graph = await GraphAnalysisValidator.get_graph(target)
            for name in ("Wildcard", "ExplicitHelper", "NoImport", "ConflictingWildcards"):
                self.assertTrue(
                    all(
                        call.destination is None
                        for call in graph.graph["calls"]
                        if call.file.name == f"{name}.java"
                    )
                )

    async def test_direct_api_rebuilds_after_source_edits_in_same_event_loop(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            first = await GraphAnalysisValidator.get_graph(target)
            self.assertNotIn(("inventory", "orders"), first.edges)
            (target / "inventory/src/main/java/NewClient.java").write_text(
                '@FeignClient(name="orders") interface NewClient {}'
            )
            second = await GraphAnalysisValidator.get_graph(target)
            self.assertIsNot(first, second)
            self.assertIn(("inventory", "orders"), second.edges)
