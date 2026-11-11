"""Real source contracts, cancellation and independent operation inventory labels."""

import asyncio
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.source import source_identity as fingerprint
from orchestrator.evaluation.static.engine import evaluate
from orchestrator.logical_analysis.contracts.provider_spec_drift import (
    ProviderSpecDriftValidator,
)
from tests.support.environment import tool_environment
from tests.support.ingestion import captured_model
from tests.support.paths import PROJECT_ROOT

CORPUS = PROJECT_ROOT / "tests/fixtures/labeled/provider-drift"


class ProviderDriftTests(unittest.IsolatedAsyncioTestCase):
    async def test_labeled_source_cases(self):
        with patch.dict(os.environ, tool_environment()):
            data = await evaluate(CORPUS / "manifest.json")
        self.assertEqual(data["counts"]["true_positive"], 6)
        for key in (
            "false_positive",
            "false_negative",
            "incomplete_cases",
            "unexpected_coverage",
            "missing_coverage",
        ):
            self.assertEqual(data["counts"][key], 0, data["cases"])
        self.assertIsNone(data["precision"])
        self.assertIsNone(data["recall"])
        self.assertTrue(all(c["elapsed_seconds"] >= 0 for c in data["cases"]))

    async def test_source_selection_and_cancellation(self):
        for framework in ("spring", "quarkus"):
            with (
                tempfile.TemporaryDirectory() as directory,
                patch.dict(os.environ, tool_environment()),
            ):
                root = Path(directory).resolve()
                target = root / "source"
                shutil.copytree(CORPUS / f"{framework}-undocumented", target)
                # Qualify imports in the isolated subject, without changing labels.
                provider = target / "producer/src/main/java/example/Provider.java"
                provider.write_text(
                    provider.read_text()
                    .replace(
                        "import org.springframework.web.bind.annotation.*;",
                        "import org.springframework.web.bind.annotation.RestController;\nimport org.springframework.web.bind.annotation.GetMapping;",
                    )
                    .replace(
                        "import jakarta.ws.rs.*;",
                        "import jakarta.ws.rs.Path;\nimport jakarta.ws.rs.Produces;\nimport jakarta.ws.rs.GET;",
                    )
                )
                before = fingerprint(target)
                model = await captured_model(target, deployment_context=target / "context.json")
                result = await ProviderSpecDriftValidator().validate(model)
                self.assertEqual(len(result.violations), 1)
                self.assertEqual(fingerprint(target), before)
                with patch(
                    "orchestrator.core.integrations.autooas.run_tool_batch",
                    side_effect=asyncio.CancelledError,
                ):
                    with self.assertRaises(asyncio.CancelledError):
                        await captured_model(target, deployment_context=target / "context.json")
                self.assertEqual(fingerprint(target), before)
