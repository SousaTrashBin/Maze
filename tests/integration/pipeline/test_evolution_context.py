"""Real contract comparisons use captured consumer facts and retain failures."""

import asyncio
import json
import os
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from orchestrator.core.application import ContractDocument
from orchestrator.core.java.models import JavaResponseKind
from orchestrator.core.results import AnalysisStatus
from orchestrator.logical_analysis.contracts.openapi_diff import OpenApiDiffValidator
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.cli import execute, parser
from orchestrator.pipeline.models import Pillar, PillarStatus
from orchestrator.pipeline.policy import DecisionPolicy
from tests.support.applications import microservices
from tests.support.environment import tool_environment
from tests.support.ingestion import captured_model
from tests.support.models import application_model


class EvolutionContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_extraction_failure_preserves_contract_findings_and_cancellation(self):
        previous = {
            "openapi": "3.0.3",
            "info": {"title": "p", "version": "1"},
            "paths": {"/items": {"get": {"responses": {"200": {"description": "OK"}}}}},
        }
        current = previous | {"paths": {"/items": {}}}
        model = application_model(
            contracts=(ContractDocument.from_schema("producer", current),),
            baseline_contracts=(ContractDocument.from_schema("producer", previous),),
            baseline_present=True,
            provider_failure="Provider extraction failed.",
            ingestion_failures=("Provider extraction failed.",),
        )
        result = await OpenApiDiffValidator().validate(model)
        self.assertEqual(len(result.violations), 1)
        self.assertIs(result.status, AnalysisStatus.FAILED)
        self.assertIsNone(result.failure_reason)
        self.assertTrue(any(issue.detail == model.provider_failure for issue in result.coverage))
        reports = tuple([await analyze(model, pillar) for pillar in Pillar])
        self.assertIs(reports[0].status, PillarStatus.INCOMPLETE)
        decision = DecisionPolicy().evaluate(reports)
        self.assertFalse(decision.allowed)
        self.assertTrue(decision.operational_failure)
        with (
            patch(
                "orchestrator.logical_analysis.contracts.openapi_diff.compare_openapi",
                new=AsyncMock(side_effect=asyncio.CancelledError),
            ),
            self.assertRaises(asyncio.CancelledError),
        ):
            await OpenApiDiffValidator().validate(model)

    async def test_matching_and_breaking_declared_contracts_keep_operational_exits(self):
        previous = {
            "openapi": "3.0.3",
            "info": {"title": "Producer", "version": "1"},
            "paths": {"/items": {"get": {"responses": {"200": {"description": "OK"}}}}},
        }
        for breaking in (False, True):
            current = previous | {"paths": {"/items": {}}} if breaking else previous
            model = application_model(
                contracts=(ContractDocument.from_schema("producer", current),),
                baseline_contracts=(ContractDocument.from_schema("producer", previous),),
                baseline_present=True,
                provider_failure="Provider extraction failed.",
                ingestion_failures=("Provider extraction failed.",),
            )
            for mode in ("report", "enforce"):
                with (
                    self.subTest(breaking=breaking, mode=mode),
                    tempfile.TemporaryDirectory() as temporary,
                ):
                    root = Path(temporary)
                    args = parser().parse_args(
                        [
                            "run",
                            "--target",
                            str(root / "source"),
                            "--output",
                            str(root / "reports"),
                            "--policy-mode",
                            mode,
                            "--no-color",
                        ]
                    )
                    with patch(
                        "orchestrator.pipeline.ingestion.build_application_model",
                        new=AsyncMock(return_value=model),
                    ):
                        self.assertEqual(await execute(args), 1)
                    saved = json.loads((root / "reports/report.json").read_text())
                    self.assertFalse(saved["analysis_complete"])
                    self.assertFalse(saved["decision"]["allowed"])
                    self.assertTrue(saved["decision"]["operational_failure"])
                    logical = next(r for r in saved["reports"] if r["pillar"] == "logical")
                    self.assertEqual(logical["status"], "INCOMPLETE")
                    comparison = next(
                        r for r in logical["results"] if r["check_id"] == "contract.openapi_diff"
                    )
                    self.assertEqual(comparison["status"], "FAILED" if breaking else "PASSED")
                    self.assertEqual(len(comparison["violations"]), int(breaking))
                    self.assertIsNone(comparison["failure_reason"])
                    self.assertTrue(
                        any(
                            issue["detail"] == model.provider_failure
                            for issue in comparison["coverage"]
                        )
                    )
                    if breaking:
                        self.assertEqual(comparison["violations"][0]["severity"], "ERROR")
                        self.assertEqual(
                            comparison["violations"][0]["rule_id"],
                            "maze:oasdiff-api-removed-without-deprecation",
                        )

    async def test_missing_provider_evidence_cannot_be_hidden_by_unrelated_documentation(self):
        previous = {
            "openapi": "3.0.3",
            "info": {"title": "Producer", "version": "1"},
            "paths": {"/items": {"get": {"responses": {"200": {"description": "OK"}}}}},
        }
        model = application_model(
            baseline_contracts=(ContractDocument.from_schema("producer", previous),),
            baseline_present=True,
            provider_failure="Required provider extraction failed.",
            ingestion_failures=("Required provider extraction failed.",),
        )
        unrelated = ContractDocument.from_schema("other", previous | {"paths": {}})
        for documents in ((), (unrelated,)):
            with self.subTest(unrelated=bool(documents)):
                result = await OpenApiDiffValidator().validate(replace(model, contracts=documents))
                self.assertIs(result.status, AnalysisStatus.INCOMPLETE)
                self.assertEqual(result.failure_reason, model.provider_failure)
                self.assertTrue(result.violations)
                self.assertTrue(all(v.severity.value == "ERROR" for v in result.violations))

    async def test_evolution_context_uses_captured_source_consumers(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            client = target / "orders/src/main/java/RemovedOperationClient.java"
            client.write_text(
                "class RemovedOperationClient {\n"
                '  static { if (System.nanoTime() != 0) throw new AssertionError("target executed"); }\n'
                "  org.springframework.web.client.RestTemplate rest;\n"
                "  void call() {\n"
                '    rest.getForObject("http://payments/items/123", String.class);\n'
                "  }\n}\n"
            )
            previous = {
                "openapi": "3.0.3",
                "info": {"title": "Payments", "version": "1"},
                "paths": {"/items/{id}": {"get": {"responses": {"200": {"description": "OK"}}}}},
            }
            specification = target / "payments/openapi.json"
            specification.write_text(json.dumps(previous))
            baseline = target.parent / "evolution-baseline"
            shutil.copytree(target, baseline)
            specification.write_text(json.dumps(previous | {"paths": {"/items/{id}": {}}}))
            model = await captured_model(target, baseline)
            call = next(
                op
                for op in model.rest.operations
                if op.file.endswith("RemovedOperationClient.java")
            )
            self.assertIs(call.response_kind, JavaResponseKind.CALL)
            shutil.rmtree(target)
            shutil.rmtree(baseline)
            result = await OpenApiDiffValidator().validate(model)
            finding = next(v for v in result.violations if "/items/{id}" in v.line_content)
            consumers = [
                e
                for e in finding.presentation.entities
                if e.label == "Known source-bound consumers"
            ]
            self.assertTrue(consumers)
            self.assertTrue(
                any(
                    "RemovedOperationClient.java" in item
                    for entity in consumers
                    for item in entity.items
                )
            )
