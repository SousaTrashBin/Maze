"""Real generation, portable preparation and independent operation inventory labels."""

import asyncio
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.analysis.cache import extraction_scope
from orchestrator.core.contracts.generation import ContractSource
from orchestrator.evaluation.static.engine import evaluate
from orchestrator.logical_analysis.contracts.provider_spec_drift import (
    ProviderSpecDriftValidator,
)
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.identity import fingerprint
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support.environment import tool_environment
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
        self.assertTrue(all(c["preparation_seconds"] is not None for c in data["cases"]))

    async def test_selection_roundtrip_tampering_and_cancellation(self):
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
                prepared = await prepare(
                    target,
                    generation_manifest=target / "generation.json",
                    deployment_manifest=target / "context.json",
                    contract_source=ContractSource.GENERATED,
                )
                prepared.save(root / "prepared")
                loaded = PreparedAnalysis.load(root / "prepared", target)
                self.assertEqual(loaded.model.contracts, prepared.model.contracts)
                self.assertEqual(
                    loaded.model.generated_contracts, prepared.model.generated_contracts
                )
                with extraction_scope(loaded.validator_cache()):
                    result = await ProviderSpecDriftValidator().validate(target)
                self.assertEqual(len(result.violations), 1)
                self.assertEqual(fingerprint(target), before)
                module = root / "prepared/contracts.json"
                module.write_text(module.read_text() + " ")
                with self.assertRaises(ValueError):
                    PreparedAnalysis.load(root / "prepared", target)
                with patch(
                    "orchestrator.core.integrations.autooas.run_tool",
                    side_effect=asyncio.CancelledError,
                ):
                    with self.assertRaises(asyncio.CancelledError):
                        await prepare(
                            target,
                            generation_manifest=target / "generation.json",
                            deployment_manifest=target / "context.json",
                        )
                self.assertEqual(fingerprint(target), before)
