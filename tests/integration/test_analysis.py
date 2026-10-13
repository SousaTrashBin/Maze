"""Exercise validators against real files and the actual Semgrep executable."""

import asyncio
import os
import unittest
from unittest.mock import AsyncMock, patch

import yaml

from orchestrator.core.analysis.cache import ExtractionCache, extraction_scope
from orchestrator.core.communication.http import rest_facts
from orchestrator.core.contracts.protobuf import extract_protobuf
from orchestrator.core.coverage import CoverageReason
from orchestrator.core.results import AnalysisStatus, Severity
from orchestrator.core.tooling.semgrep import run_semgrep
from orchestrator.evaluation.engine import evaluate
from orchestrator.logical_analysis.contract_analysis.openapi_diff import OpenApiDiffValidator
from orchestrator.logical_analysis.contract_analysis.rest_compatibility import (
    RestCompatibilityValidator,
)
from orchestrator.logical_analysis.graph_analysis.base_graph import GraphAnalysisValidator
from tests.support import BASELINE, PROJECT_ROOT, microservices, require_semgrep, tool_environment


class ContractIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_yaml_refs_are_compatible_but_directional_contract_changes_fail(self) -> None:
        evidence = await evaluate(PROJECT_ROOT / "tests/fixtures/labeled/manifest.json")
        self.assertEqual(evidence["counts"]["true_positive"], 3)
        self.assertEqual(evidence["counts"]["true_negative_cases"], 1)
        self.assertEqual(evidence["counts"]["false_positive"], 0)
        self.assertEqual(evidence["counts"]["false_negative"], 0)
        self.assertEqual(evidence["counts"]["unevaluated_cases"], 2)
        self.assertIsNone(evidence["precision"])
        self.assertIsNone(evidence["recall"])
        with microservices() as target:
            client = target / "orders/src/main/java/BoundedClient.java"
            client.write_text(
                '@org.springframework.cloud.openfeign.FeignClient(name="payments") interface Client { @GetMapping("/items/{id}") Integer item(@PathVariable("id") String id); }'
            )
            extraction = await rest_facts(target)
            self.assertTrue(any(op.path == "/items/{id}" for op in extraction.operations))
            proto = target / "orders/schema.proto"
            proto.write_text('syntax="proto3"; package shop; import "other.proto";')
            bundle = extract_protobuf(target)
            self.assertTrue(bundle.coverage)
            self.assertEqual(bundle.contracts, ())
            validator = OpenApiDiffValidator(BASELINE)
            compatible = await validator.validate(target)
            self.assertIs(compatible.status, AnalysisStatus.PASSED)
            self.assertEqual(compatible.violations_count, 0)
            path = target / "orders/src/main/resources/openapi.yaml"
            spec = yaml.safe_load(path.read_text())
            request = spec["components"]["schemas"]["Order"]
            request["properties"]["state"]["enum"] = ["pending"]
            request["required"] = ["state"]
            response = spec["paths"]["/api/v1/orders"]["post"]["responses"]["200"]["content"][
                "application/json"
            ]["schema"]
            response["properties"]["state"]["enum"] = ["pending", "paid"]
            path.write_text(yaml.safe_dump(spec))
            breaking = await validator.validate(target)
            self.assertIs(breaking.status, AnalysisStatus.FAILED)
            self.assertEqual(breaking.violations_count, 3)
            self.assertTrue(all(v.severity is Severity.ERROR for v in breaking.violations))
            self.assertEqual(
                {v.rule_id for v in breaking.violations},
                {
                    "maze:oasdiff-request-property-enum-value-removed",
                    "maze:oasdiff-request-property-became-required",
                    "maze:oasdiff-response-property-enum-value-added",
                },
            )


class GraphIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_scan_extracts_calls_excludes_tests_and_reuses_graph(self) -> None:
        require_semgrep()
        with (
            microservices() as target,
            extraction_scope(ExtractionCache(target)),
            patch.dict(os.environ, tool_environment()),
            patch(
                "orchestrator.core.communication.topology.run_semgrep",
                new=AsyncMock(wraps=run_semgrep),
            ) as scan,
        ):
            graphs = await asyncio.gather(
                *(GraphAnalysisValidator.get_graph(target) for _ in range(3)),
                return_exceptions=True,
            )
            for graph in graphs:
                if isinstance(graph, BaseException):
                    raise graph
            self.assertEqual(scan.await_count, 1)  # Spy only: the real scanner still executes.
            self.assertTrue(all(graph is graphs[0] for graph in graphs))
            self.assertEqual(set(graphs[0].nodes), {"orders", "payments", "inventory"})
            self.assertEqual(
                set(graphs[0].edges), {("orders", "payments"), ("payments", "inventory")}
            )
            # External WebClient hosts do not become graph nodes.
            unresolved = graphs[0].graph["unresolved_calls"]
            self.assertEqual(len(unresolved), 1)
            self.assertEqual(unresolved[0].file.name, "InventoryClient.java")
            calls = graphs[0].graph["calls"]
            self.assertEqual(
                {(call.source, call.destination) for call in calls},
                {("orders", "payments"), ("payments", "inventory"), ("payments", None)},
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
            graph = await GraphAnalysisValidator.get_graph(target)
            self.assertIn(("orders", "payments"), graph.edges)
            self.assertNotIn(("orders", "inventory"), graph.edges)
            extraction = await rest_facts(target)
            calls = [op for op in extraction.operations if op.source == "orders"]
            self.assertEqual(len(calls), 1)
            self.assertEqual(
                (calls[0].path, calls[0].response_type), ("/items", "java.lang.Integer")
            )
            result = await RestCompatibilityValidator().validate(target)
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
            result = await RestCompatibilityValidator().validate(target)
            self.assertTrue(
                any(
                    violation.file == str(path)
                    and "does not declare REST path /items" in violation.issue
                    for violation in result.violations
                )
            )
