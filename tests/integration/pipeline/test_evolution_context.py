"""Evolution context reuses real prepared source facts across job boundaries."""

import asyncio
import json
import os
import shutil
import unittest
from unittest.mock import patch

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.analysis.context import AnalysisContext, ContractFacts
from orchestrator.core.java.models import JavaResponseKind
from orchestrator.core.results import AnalysisStatus
from orchestrator.core.tooling.errors import ScanError
from orchestrator.logical_analysis.contracts.openapi_diff import OpenApiDiffValidator
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.identity import fingerprint
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support.applications import microservices
from tests.support.environment import tool_environment


class EvolutionContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_enrichment_failure_preserves_generic_findings_and_incomplete_status(self):
        with microservices() as target:
            baseline = target.parent / "baseline"
            baseline.mkdir()
            previous = {
                "openapi": "3.0.3",
                "info": {"title": "p", "version": "1"},
                "paths": {"/items": {"get": {"responses": {"200": {"description": "OK"}}}}},
            }
            current = previous | {"paths": {"/items": {}}}
            context = AnalysisContext(ExtractionCache(target))
            for failure in (ScanError("Java unavailable"), TimeoutError("Java timed out")):
                with (
                    self.subTest(failure=type(failure).__name__),
                    patch.object(
                        AnalysisContext,
                        "contracts",
                        side_effect=(
                            ContractFacts({"producer": previous}, {}, ()),
                            ContractFacts({"producer": current}, {}, ()),
                        ),
                    ),
                    patch.object(AnalysisContext, "rest", side_effect=failure),
                ):
                    result = await OpenApiDiffValidator(baseline).validate_context(context)
                self.assertEqual(len(result.violations), 1)
                self.assertIs(result.status, AnalysisStatus.INCOMPLETE)
                self.assertIn("consumer context", result.failure_reason.lower())
                self.assertTrue(result.coverage)
            with (
                patch.object(
                    AnalysisContext,
                    "contracts",
                    side_effect=(
                        ContractFacts({"producer": previous}, {}, ()),
                        ContractFacts({"producer": current}, {}, ()),
                    ),
                ),
                patch.object(AnalysisContext, "rest", side_effect=asyncio.CancelledError),
                self.assertRaises(asyncio.CancelledError),
            ):
                await OpenApiDiffValidator(baseline).validate_context(context)

    async def test_evolution_context_reuses_prepared_rest(self):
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
            before, baseline_before = fingerprint(target), fingerprint(baseline)
            prepared = await prepare(target, baseline)
            call = next(
                op
                for op in prepared.model.rest.operations
                if op.file.endswith("/RemovedOperationClient.java")
            )
            self.assertEqual(
                (call.source, call.destination, call.method, call.path, call.response_kind),
                ("orders", "payments", "GET", "/items/123", JavaResponseKind.CALL),
            )
            bundle = target.parent / "evolution-prepared"
            prepared.save(bundle)
            loaded = PreparedAnalysis.load(bundle, target, baseline)
            self.assertEqual(loaded.model.rest, prepared.model.rest)
            with (
                patch(
                    "orchestrator.core.communication.http.rest_facts",
                    side_effect=AssertionError("Prepared facts must be reused"),
                ),
                patch(
                    "orchestrator.core.analysis.context.rest_facts",
                    side_effect=AssertionError("Prepared facts must be reused"),
                ),
                patch(
                    "orchestrator.core.java.extraction.run_tool",
                    side_effect=AssertionError("Prepared facts must be reused"),
                ),
            ):
                result = await OpenApiDiffValidator(baseline).validate_context(
                    loaded.analysis_context()
                )
            removed = [
                v
                for v in result.violations
                if v.rule_id == ("maze:oasdiff-api-removed-without-deprecation")
            ]
            self.assertEqual(len(removed), 1)
            assert removed[0].presentation is not None
            entity = next(
                e
                for e in removed[0].presentation.entities
                if e.label == "Known source-bound consumers"
            )
            self.assertTrue(
                any(f"{call.file}:{call.line}:{call.column}" in item for item in entity.items)
            )
            self.assertIn("source call site", entity.items[0])
            self.assertEqual(
                result.coverage,
                (
                    *loaded.model.baseline_contract_coverage,
                    *loaded.model.contract_coverage,
                    *loaded.model.rest.coverage,
                ),
            )
            self.assertEqual(
                (fingerprint(target), fingerprint(baseline)), (before, baseline_before)
            )
            self.assertEqual(list(target.rglob("*.class")), [])
