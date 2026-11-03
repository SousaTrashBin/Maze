"""Exercise validators against real files and the actual Semgrep executable."""

import os
import unittest
from unittest.mock import patch

import yaml

from orchestrator.core.communication.http import rest_facts
from orchestrator.core.coverage import CoverageReason
from orchestrator.logical_analysis.contracts.rest_compatibility import (
    RestCompatibilityValidator,
)
from orchestrator.logical_analysis.graph.base import GraphAnalysisValidator
from tests.support.applications import microservices
from tests.support.environment import require_semgrep, tool_environment
from tests.support.ingestion import captured_model


class GraphIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_scan_extracts_calls_excludes_tests_and_reuses_graph(self) -> None:
        require_semgrep()
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            model = await captured_model(target)
            with patch(
                "orchestrator.core.communication.topology.extract_topology",
                side_effect=AssertionError("Extraction finished"),
            ):
                graphs = [GraphAnalysisValidator.model_graph(model) for _ in range(3)]
            self.assertTrue(all(set(graph.edges) == set(graphs[0].edges) for graph in graphs))
            self.assertEqual(set(graphs[0].nodes), {"orders", "payments", "inventory"})
            self.assertEqual(
                set(graphs[0].edges), {("orders", "payments"), ("payments", "inventory")}
            )
            # WebClient construction without a request does not become a call.
            unresolved = graphs[0].graph["unresolved_calls"]
            self.assertEqual(len(unresolved), 0)
            calls = graphs[0].graph["calls"]
            self.assertEqual(
                {(call.source, call.destination) for call in calls},
                {("orders", "payments"), ("payments", "inventory")},
            )
            self.assertTrue(
                all(
                    not call.file.is_absolute() and call.line > 0 and call.check_id
                    for call in calls
                )
            )


class StructuralTopologyTests(unittest.IsolatedAsyncioTestCase):
    async def test_multiline_calls_are_extracted_but_commented_calls_are_not(self):
        require_semgrep()
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            path = target / "orders/src/main/java/PaymentsClient.java"
            path.write_text(
                'class Client { org.springframework.web.client.RestTemplate rest; void call() { Object x = rest.getForObject(\n"http://payments/items",\nInteger.class); } // rest.getForObject("http://inventory/items", Integer.class);\n}'
            )
            graph = GraphAnalysisValidator.model_graph(await captured_model(target))
            self.assertIn(("orders", "payments"), graph.edges)
            self.assertNotIn(("orders", "inventory"), graph.edges)
            extraction = await rest_facts(target)
            calls = [op for op in extraction.operations if op.source == "orders"]
            self.assertEqual(len(calls), 1)
            self.assertEqual(
                (calls[0].path, calls[0].response_type), ("/items", "java.lang.Integer")
            )
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            self.assertTrue(
                any(
                    issue.file == calls[0].file and issue.reason is CoverageReason.MISSING_CONTRACT
                    for issue in result.coverage
                )
            )
            (target / "payments/openapi.yaml").write_text(
                yaml.safe_dump(
                    {"openapi": "3.0.3", "paths": {"/other": {"get": {"responses": {}}}}}
                )
            )
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            self.assertTrue(
                any(
                    violation.file == path.relative_to(target).as_posix()
                    and "does not declare REST path /items" in violation.issue
                    for violation in result.violations
                )
            )
