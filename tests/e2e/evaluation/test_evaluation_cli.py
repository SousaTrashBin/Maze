"""The evaluation CLI preserves partial evidence and protects its source dataset."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support.environment import tool_environment
from tests.support.paths import PROJECT_ROOT


class EvaluationCliTests(unittest.TestCase):
    def test_expected_coverage_remains_partial_and_returns_nonzero(self) -> None:
        fixture = PROJECT_ROOT / "tests/fixtures/labeled/cross-service"
        labels = json.loads((fixture / "manifest.json").read_text())
        case = next(c for c in labels["cases"] if c["id"] == "rest-unresolved-destination")
        with tempfile.TemporaryDirectory(prefix="maze-evidence-") as directory:
            root = Path(directory)
            corpus = root / "corpus"
            shutil.copytree(fixture / case["target"], corpus / case["target"])
            manifest = corpus / "manifest.json"
            manifest.write_text(json.dumps(labels | {"cases": [case]}))
            output = root / "evidence.json"
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "orchestrator.evaluation",
                    "--manifest",
                    str(manifest),
                    "--output",
                    str(output),
                ],
                cwd=PROJECT_ROOT,
                env=tool_environment(),
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            report = json.loads(output.read_text())
        self.assertEqual(report["counts"]["unevaluated_cases"], 1)
        self.assertEqual(report["counts"]["true_negative_cases"], 0)
        self.assertEqual(report["counts"]["unexpected_coverage"], 0)
        self.assertEqual(report["counts"]["missing_coverage"], 0)
        self.assertIsNone(report["precision"])
        self.assertIsNone(report["recall"])

    def test_output_inside_dataset_is_rejected_before_analysis(self) -> None:
        with tempfile.TemporaryDirectory(prefix="maze-evidence-") as directory:
            root = Path(directory)
            output = root / "report.json"
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "orchestrator.evaluation",
                    "--manifest",
                    str(root / "manifest.json"),
                    "--output",
                    str(output),
                ],
                cwd=PROJECT_ROOT,
                env=tool_environment(),
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("output must be outside the dataset", result.stderr)
            self.assertFalse(output.exists())
