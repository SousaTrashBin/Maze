"""Research-engine variants share independent fixture labels and portable evidence."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.evaluation.static.comparison import compare
from orchestrator.pipeline.preparation.identity import fingerprint
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support.environment import tool_environment
from tests.support.paths import PROJECT_ROOT


class IntegrationComparisonTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_variants_compare_stale_contracts_and_aligned_controls(self):
        fixture = PROJECT_ROOT / "tests/fixtures/labeled/integrations"
        labels = json.loads((fixture / "manifest.json").read_text())
        cases = [c for c in labels["cases"] if c["id"].endswith(("stale-broken", "aligned-clean"))]
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            root = Path(temporary).resolve()
            corpus = root / "corpus"
            for case in cases:
                shutil.copytree(fixture / case["target"], corpus / case["target"])
            manifest = corpus / "manifest.json"
            manifest.write_text(json.dumps(labels | {"cases": cases}))
            before = fingerprint(corpus)
            result = await compare(manifest, root / "result.json")
            self.assertEqual(fingerprint(corpus), before)
            self.assertEqual(
                {v["name"] for v in result["variants"]},
                {"native", "code2dfd", "autooas", "combined"},
            )
            for variant in result["variants"]:
                generated = variant["name"] in {"autooas", "combined"}
                self.assertEqual(variant["counts"]["false_positive"], 0)
                self.assertEqual(variant["counts"]["false_negative"], 0 if generated else 2)
                self.assertEqual(variant["counts"]["true_positive"], 2 if generated else 0)
                self.assertIsNone(variant["precision"])
                self.assertIsNone(variant["recall"])
                self.assertEqual(variant["counts"]["incomplete_cases"], 0)
                for row in variant["cases"]:
                    case = next(c for c in cases if c["id"] == row["id"])
                    self.assertGreaterEqual(row["preparation_seconds"], 0)
                    self.assertEqual(row["unknown_client_bindings"], 0)
                    self.assertEqual(
                        bool(row["code2dfd_revision"]), variant["name"] in {"code2dfd", "combined"}
                    )
                    self.assertEqual(bool(row["generated_contracts"]), generated)
                    prepared = PreparedAnalysis.load(
                        root / row["artifact"] / "prepared", corpus / case["target"]
                    )
                    self.assertEqual(
                        prepared.preparation_fingerprint, row["preparation_fingerprint"]
                    )
                    self.assertTrue((root / row["artifact"] / "result.json").exists())
            with self.assertRaisesRegex(ValueError, "already exist"):
                await compare(manifest, root / "result.json")
