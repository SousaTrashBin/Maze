"""Real source contracts and offline consumption of directional nested facts."""

import asyncio
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.source import source_identity as fingerprint
from orchestrator.evaluation.static.engine import evaluate
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.ingestion import build_application_model
from orchestrator.pipeline.models import Pillar
from tests.support.environment import tool_environment
from tests.support.paths import PROJECT_ROOT

CORPUS = PROJECT_ROOT / "tests/fixtures/labeled/wire-contracts"


class WireContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_independent_labels_with_real_generators_for_both_frameworks(self):
        with tempfile.TemporaryDirectory(), patch.dict(os.environ, tool_environment()):
            result = await evaluate(CORPUS / "manifest-presence.json")
        self.assertEqual(result["counts"]["true_positive"], 4, result["cases"])
        findings = [finding for case in result["cases"] for finding in case["actual_findings"]]
        self.assertEqual(sum(f["severity"] == "ERROR" for f in findings), 4)
        self.assertEqual(sum(f["severity"] == "WARNING" for f in findings), 0)
        for key in (
            "false_positive",
            "false_negative",
            "incomplete_cases",
            "missing_coverage",
            "unexpected_coverage",
        ):
            self.assertEqual(result["counts"][key], 0, (key, result["cases"]))
        self.assertIsNone(result["precision"])
        self.assertIsNone(result["recall"])

    async def test_captured_wire_facts_survive_source_removal_and_cancellation_propagates(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory)
            source = root / "source"
            shutil.copytree(CORPUS / "quarkus-request-mismatch", source)
            before = fingerprint(source)
            model = await build_application_model(source)
            self.assertEqual(fingerprint(source), before)
            shutil.copytree(source, root / "relocated")
            expected = (await analyze(model, Pillar.LOGICAL)).to_dict()
            shutil.rmtree(source)
            self.assertTrue(model.rest.dtos)
            with (
                patch(
                    "orchestrator.core.java.extraction.run_tool_batch",
                    side_effect=AssertionError("Reuse saved Java facts"),
                ),
                patch(
                    "orchestrator.core.contracts.generation.generate_autooas_batch",
                    side_effect=AssertionError("Reuse saved provider facts"),
                ),
            ):
                report = await analyze(model, Pillar.LOGICAL)
            self.assertEqual(report.to_dict(), expected)
            with patch(
                "orchestrator.core.java.extraction.run_tool_batch",
                side_effect=asyncio.CancelledError,
            ):
                with self.assertRaises(asyncio.CancelledError):
                    await build_application_model(root / "relocated")
