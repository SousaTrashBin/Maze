"""Exercise validators against real files and the actual Semgrep executable."""

import unittest

import yaml

from orchestrator.core.analysis.cache import ExtractionCache, extraction_scope
from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.communication.http import rest_facts
from orchestrator.core.contracts.protobuf import extract_protobuf
from orchestrator.core.results import AnalysisStatus, Severity
from orchestrator.evaluation.static.engine import evaluate
from orchestrator.logical_analysis.contracts.openapi_diff import OpenApiDiffValidator
from tests.support.applications import microservices
from tests.support.paths import BASELINE, PROJECT_ROOT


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
            with extraction_scope(ExtractionCache(target, extraction_mode=ExtractionMode.NATIVE)):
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
            with extraction_scope(ExtractionCache(target, extraction_mode=ExtractionMode.NATIVE)):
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
