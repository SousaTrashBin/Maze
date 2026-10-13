"""Real-engine comparisons preserve topology evidence rather than fitting the oracle."""

import asyncio
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.tooling.errors import ScanError
from orchestrator.evaluation.static.comparison import Variant, compare
from orchestrator.evaluation.static.engine import evaluate
from orchestrator.evaluation.static.manifest import load_manifest
from orchestrator.pipeline.preparation.identity import fingerprint
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support.environment import tool_environment
from tests.support.paths import PROJECT_ROOT

CORPUS = PROJECT_ROOT / "tests/fixtures/labeled/topology"


class TopologyComparisonTests(unittest.IsolatedAsyncioTestCase):
    async def test_lookalikes_do_not_create_calls_in_either_engine(self):
        labels = json.loads((CORPUS / "manifest.json").read_text())
        cases = [c for c in labels["cases"] if c["id"].endswith("lookalike")]
        self.assertEqual(len(cases), 4)
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            root = Path(temporary).resolve()
            corpus = root / "corpus"
            for case in cases:
                shutil.copytree(CORPUS / case["target"], corpus / case["target"])
            manifest = corpus / "manifest.json"
            manifest.write_text(json.dumps(labels | {"cases": cases}))
            before = fingerprint(corpus)
            result = await compare(
                manifest, root / "result.json", (Variant.NATIVE, Variant.CODE2DFD)
            )
            parsed = {c.id: c for c in load_manifest(manifest).cases}
            for variant in result["variants"]:
                for row in variant["cases"]:
                    self.assertIsNone(row["failure_reason"])
                    self.assertEqual(
                        row["topology"]["edges"], [{"source": "b", "destination": "a"}]
                    )
                    self.assertEqual(row["topology"]["counts"]["extra_edges"], 0)
                    self.assertEqual(row["topology"]["counts"]["missed_edges"], 0)
                    self.assertEqual(row["topology"]["cycles"], [])
                    loaded = PreparedAnalysis.load(
                        root / row["artifact"] / "prepared", parsed[row["id"]].target
                    )
                    if variant["name"] == "code2dfd" and row["id"] == "spring-receiver-lookalike":
                        self.assertTrue(
                            any(
                                r["kind"] == "HTTP" and not r["imported_as_call"]
                                for r in row["topology"]["relationships"]
                            )
                        )
                        self.assertTrue(
                            any(
                                "lacks a matching supported source HTTP binding" in c.detail
                                for c in loaded.model.coverage
                            )
                        )
            self.assertEqual(fingerprint(corpus), before)

    async def test_real_variants_parallel_external_and_unsupported_recovery(self):
        labels = json.loads((CORPUS / "manifest.json").read_text())
        cases = [
            c
            for c in labels["cases"]
            if c["id"]
            in (
                "spring-parallel",
                "quarkus-parallel",
                "spring-external",
                "quarkus-external",
                "spring-helper",
                "quarkus-helper",
            )
        ]
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            root = Path(temporary).resolve()
            corpus = root / "corpus"
            for case in cases:
                shutil.copytree(CORPUS / case["target"], corpus / case["target"])
            manifest = corpus / "manifest.json"
            manifest.write_text(json.dumps(labels | {"cases": cases}))
            before = fingerprint(corpus)
            result = await compare(
                manifest, root / "result.json", (Variant.NATIVE, Variant.CODE2DFD)
            )
            self.assertEqual(result["selected_variants"], ["native", "code2dfd"])
            self.assertEqual(result["schema_version"], 4)
            self.assertEqual(fingerprint(corpus), before)
            parsed = {c.id: c for c in load_manifest(manifest).cases}
            for variant in result["variants"]:
                self.assertIsNone(variant["precision"])
                for row in variant["cases"]:
                    if row["failure_reason"]:
                        # A measured upstream duplicate-flow failure is not an edge miss.
                        self.assertEqual(
                            (variant["name"], row["id"]), ("code2dfd", "spring-parallel")
                        )
                        self.assertEqual(row["counts"]["incomplete_cases"], 1)
                        self.assertEqual(row["counts"]["false_negative"], 0)
                        self.assertIsNone(row["topology"])
                        continue
                    loaded = PreparedAnalysis.load(
                        root / row["artifact"] / "prepared", parsed[row["id"]].target
                    )
                    self.assertEqual(loaded.preparation_fingerprint, row["preparation_fingerprint"])
                    topology = row["topology"]
                    if row["id"].endswith("parallel"):
                        self.assertEqual(len(topology["edges"]), 2)
                        self.assertEqual(topology["counts"]["missed_edges"], 0)
                        self.assertGreater(len(topology["evidence"]), len(topology["edges"]))
                    if row["id"].endswith("external"):
                        self.assertEqual(topology["edges"], [{"source": "b", "destination": "a"}])
                        self.assertEqual(topology["unresolved"], [])
                        self.assertTrue(
                            any(e["destination_kind"] == "external" for e in topology["evidence"])
                        )
                    if variant["name"] == "code2dfd" and not row["id"].endswith("helper"):
                        self.assertTrue(
                            any(
                                e["origin"] == "code2dfd_binding_supplied"
                                for e in topology["evidence"]
                            )
                        )
                    self.assertTrue(
                        all(
                            r["kind"] == "HTTP"
                            for r in topology["relationships"]
                            if r["imported_as_call"]
                        )
                    )
                    if row["id"].endswith("quarkus-helper"):
                        self.assertGreater(topology["counts"]["missed_edges"], 0)
            # A preparation module cannot be silently altered in retained artifacts.
            row = result["variants"][0]["cases"][0]
            module = root / row["artifact"] / "prepared/topology.json"
            module.write_text(module.read_text() + " ")
            with self.assertRaises(ValueError):
                PreparedAnalysis.load(module.parent, parsed[row["id"]].target)

    async def test_selection_failures_and_cancellation_do_not_become_misses(self):
        labels = json.loads((CORPUS / "manifest.json").read_text())
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            case = labels["cases"][0]
            shutil.copytree(CORPUS / case["target"], root / "corpus" / case["target"])
            manifest = root / "corpus/manifest.json"
            manifest.write_text(json.dumps(labels | {"cases": [case]}))
            with self.assertRaisesRegex(ValueError, "Topology labels require"):
                await evaluate(manifest)
            for variants in ((), (Variant.NATIVE, Variant.NATIVE)):
                with self.assertRaisesRegex(ValueError, "unique"):
                    await compare(manifest, root / "invalid.json", variants)
            with self.assertRaisesRegex(ValueError, "generation_manifest"):
                await compare(manifest, root / "generation.json")
            with patch(
                "orchestrator.evaluation.static.comparison.prepare",
                side_effect=ScanError("Unavailable"),
            ):
                result = await compare(manifest, root / "failed.json", (Variant.NATIVE,))
            variant = result["variants"][0]
            self.assertEqual(variant["recovery_counts"]["incomplete_cases"], 1)
            self.assertEqual(variant["recovery_counts"]["missed_edges"], 0)
            self.assertIsNone(variant["cases"][0]["topology"])
            self.assertIsNone(variant["cases"][0]["changes_from_native"])
            with patch(
                "orchestrator.evaluation.static.comparison.prepare",
                side_effect=asyncio.CancelledError,
            ):
                with self.assertRaises(asyncio.CancelledError):
                    await compare(manifest, root / "cancelled.json", (Variant.NATIVE,))
            self.assertFalse((root / "cancelled.json").exists())
