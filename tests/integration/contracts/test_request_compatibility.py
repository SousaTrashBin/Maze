"""Real JavaParser request facts remain conservative and portable across jobs."""

import asyncio
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from orchestrator.core.communication.http import rest_facts
from orchestrator.core.results import AnalysisStatus, Severity
from orchestrator.core.tooling.errors import ScanError
from orchestrator.logical_analysis.contracts.rest_compatibility import (
    RestCompatibilityValidator,
)
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.models import Pillar, PillarStatus
from orchestrator.pipeline.policy import DecisionPolicy
from tests.support.applications import microservices
from tests.support.environment import tool_environment
from tests.support.ingestion import captured_model
from tests.support.paths import PROJECT_ROOT


class RequestExtractionTests(unittest.IsolatedAsyncioTestCase):
    async def test_request_facts_survive_source_removal(self):
        source = PROJECT_ROOT / "tests/fixtures/labeled/cross-service/quarkus-request-dto-mismatch"
        with (
            tempfile.TemporaryDirectory(prefix="maze-request-") as directory,
            patch.dict(os.environ, tool_environment()),
        ):
            root = Path(directory)
            target = root / "source"
            shutil.copytree(source, target)
            model = await captured_model(target)
            operation = model.rest.operations[0]
            self.assertEqual(operation.request_type, "Item")
            self.assertEqual(operation.request_media, ("application/json",))
            self.assertTrue(operation.request_present)
            shutil.rmtree(target)
            with patch(
                "orchestrator.core.java.extraction.run_tool_batch",
                side_effect=ScanError("Must reuse captured facts"),
            ):
                result = await RestCompatibilityValidator().validate(model)
            self.assertEqual(len(result.violations), 1, [v.issue for v in result.violations])
            self.assertIn("request field name", result.violations[0].issue)

    async def test_custom_client_policy_and_resttemplate_calls_do_not_guess_bodies(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            for file in target.rglob("*.java"):
                file.unlink()
            java = target / "orders/src/main/java"
            (java / "Feign.java").write_text(
                '@org.springframework.cloud.openfeign.FeignClient(name="payments", configuration=CustomEncoder.class) interface Client { @PostMapping(value="/items", consumes="application/json") Integer send(@RequestBody Double body); }'
            )
            (java / "Quarkus.java").write_text(
                '@org.eclipse.microprofile.rest.client.inject.RegisterRestClient(baseUri="http://payments") interface Other { @POST @Path("/items") @Consumes("application/json") Integer send(Double body); @ClientObjectMapper static Object mapper(Object original) { return original; } }'
            )
            (java / "Template.java").write_text(
                'class Template { org.springframework.web.client.RestTemplate rest; @Override Integer enclosing() {\n rest.put("http://payments/items", null);\n return rest.postForObject("http://payments/items", new Item(), Integer.class);\n } }'
            )
            (java / "Item.java").write_text("public record Item(String name) {}")
            spec = {
                "openapi": "3.0.3",
                "info": {"title": "Items", "version": "1"},
                "paths": {
                    "/items": {
                        method: {
                            "requestBody": {
                                "required": True,
                                "content": {"application/json": {"schema": {"type": "integer"}}},
                            },
                            "responses": {
                                "200": {
                                    "description": "OK",
                                    "content": {
                                        "application/json": {"schema": {"type": "integer"}}
                                    },
                                }
                            },
                        }
                        for method in ["post", "put"]
                    }
                },
            }
            (target / "payments/openapi.json").write_text(json.dumps(spec))
            facts = await rest_facts(target)
            for operation in facts.operations:
                if operation.file.endswith(("Feign.java", "Quarkus.java")):
                    self.assertIsNone(operation.request_present)
                elif operation.call_name == "postForObject":
                    self.assertEqual(operation.request_type, "Item")
                    self.assertEqual(operation.response_type, "java.lang.Integer")
                    self.assertIsNone(operation.request_media)
                elif operation.call_name == "put":
                    self.assertFalse(operation.request_present)
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            self.assertEqual(len(result.violations), 1, [v.issue for v in result.violations])
            self.assertIn("requires a request body for PUT", result.violations[0].issue)
            self.assertTrue(any("media selection" in c.detail for c in result.coverage))
            self.assertEqual(list(target.rglob("*.class")), [])

    async def test_topology_failure_retains_real_request_evidence_and_blocks_acceptance(self):
        source = PROJECT_ROOT / "tests/fixtures/labeled/cross-service/quarkus-request-dto-mismatch"
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            target, baseline = Path(temporary) / "source", Path(temporary) / "baseline"
            shutil.copytree(source, target)
            shutil.copytree(source, baseline)
            normal = await captured_model(target, baseline)
            expected = await RestCompatibilityValidator().validate(normal)
            with patch(
                "orchestrator.core.communication.topology.extract_code2dfd",
                new=AsyncMock(side_effect=ScanError("Injected architecture engine failure")),
            ) as failed_engine:
                partial = await captured_model(target, baseline)
            failed_engine.assert_awaited_once()
            self.assertTrue(partial.rest.operations)
            self.assertTrue(partial.contracts)
            self.assertTrue(partial.baseline_contracts)
            self.assertTrue(partial.topology_failure)
            self.assertTrue(partial.ingestion_failures)
            with (
                patch(
                    "orchestrator.core.communication.topology.extract_code2dfd",
                    new=AsyncMock(side_effect=asyncio.CancelledError),
                ),
                self.assertRaises(asyncio.CancelledError),
            ):
                await captured_model(target, baseline)
            self.assertFalse(list(target.rglob("*.class")))
            shutil.rmtree(target)
            shutil.rmtree(baseline)
            reports = tuple([await analyze(partial, pillar) for pillar in Pillar])
            logical = reports[0]
            self.assertIs(logical.status, PillarStatus.INCOMPLETE)
            result = next(
                r for r in logical.analysis.results if r.check_id == "contract.rest_compatibility"
            )
            self.assertEqual(result.violations, expected.violations)
            self.assertEqual(len(result.violations), 1)
            self.assertIs(result.violations[0].severity, Severity.ERROR)
            self.assertTrue(result.violations[0].presentation.sources)
            self.assertIn("request field name", result.violations[0].issue)
            for check in (
                "graph.cyclic_dependency",
                "graph.message_chains",
                "graph.hublike_dependency",
            ):
                affected = next(r for r in logical.analysis.results if r.check_id == check)
                self.assertIs(affected.status, AnalysisStatus.INCOMPLETE)
                self.assertEqual(affected.failure_reason, partial.topology_failure)
            declared = next(
                r for r in logical.analysis.results if r.check_id == "contract.openapi_diff"
            )
            self.assertIsNone(declared.failure_reason)
            self.assertIsNone(declared.skipped_reason)
            decision = DecisionPolicy(expected_settings=logical.analysis_settings).evaluate(reports)
            self.assertFalse(decision.allowed)
            self.assertTrue(decision.operational_failure)
            for report in reports[1:]:
                # Security is unimplemented; report-only energy abstains without a baseline.
                self.assertIs(
                    report.status,
                    PillarStatus.INCOMPLETE
                    if report.pillar is Pillar.ENERGY
                    else PillarStatus.NOT_IMPLEMENTED,
                )
                self.assertIsNone(report.to_dict()["metrics"])
