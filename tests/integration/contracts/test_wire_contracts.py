"""Real provider generation and portable consumption of directional nested facts."""

import asyncio
import json
import os
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.contracts.generation import ContractSource
from orchestrator.core.java.models import JavaField
from orchestrator.core.java.serialization import SerializerKind
from orchestrator.evaluation.static.comparison import Variant, compare
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.models import Pillar
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.identity import fingerprint
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support.environment import tool_environment
from tests.support.paths import PROJECT_ROOT

CORPUS = PROJECT_ROOT / "tests/fixtures/labeled/wire-contracts"


class WireContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_independent_labels_with_real_generators_for_both_frameworks(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            data = await compare(
                CORPUS / "manifest-presence.json",
                Path(directory) / "result.json",
                (Variant.AUTOOAS,),
            )
        result = data["variants"][0]
        self.assertEqual(result["counts"]["true_positive"], 4, result["cases"])
        findings = [finding for case in result["cases"] for finding in case["actual_findings"]]
        self.assertEqual(sum(f["severity"] == "ERROR" for f in findings), 4)
        # Source-only provider generation cannot establish null/presence guarantees.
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

    async def test_portable_wire_facts_and_tamper_rejection(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory)
            source = root / "source"
            shutil.copytree(CORPUS / "quarkus-request-mismatch", source)
            before = fingerprint(source)
            prepared = await prepare(
                source,
                generation_manifest=source / "generation.json",
                contract_source=ContractSource.GENERATED,
            )
            self.assertEqual(fingerprint(source), before)
            prepared.save(root / "prepared")
            shutil.copytree(source, root / "relocated")
            loaded = PreparedAnalysis.load(root / "prepared", root / "relocated")
            self.assertEqual(loaded.model.rest.dtos, prepared.model.rest.dtos)
            with (
                patch(
                    "orchestrator.core.java.extraction.run_tool",
                    side_effect=AssertionError("Reuse saved Java facts"),
                ),
                patch(
                    "orchestrator.core.contracts.generation.generate_autooas",
                    side_effect=AssertionError("Reuse saved provider facts"),
                ),
            ):
                report = await analyze(loaded, Pillar.LOGICAL)
            self.assertIsNotNone(report.analysis)
            consumer = next(
                d
                for d in loaded.model.rest.dtos
                if d.name == "example.Item" and d.service == "consumer"
            )
            changed = replace(consumer, serializer=SerializerKind.UNKNOWN)
            dtos = tuple(changed if d == consumer else d for d in loaded.model.rest.dtos)
            forged = replace(
                loaded, model=replace(loaded.model, rest=replace(loaded.model.rest, dtos=dtos))
            )
            with self.assertRaises(ValueError):
                forged.verify()
            for value in (None, True, "true"):
                wire = json.loads(json.dumps(loaded.to_dict()["java_dtos"][0]["fields"][0]))
                wire["serialize"] = value
                if value is True:
                    wire["shape"]["name"] = "forged.Type"
                with self.assertRaises(ValueError):
                    JavaField.parse(wire)
            with patch(
                "orchestrator.core.java.extraction.run_tool", side_effect=asyncio.CancelledError
            ):
                with self.assertRaises(asyncio.CancelledError):
                    await prepare(source, generation_manifest=source / "generation.json")
