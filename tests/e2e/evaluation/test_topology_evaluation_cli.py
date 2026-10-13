"""Topology-only comparisons and portable analysis work across separate processes."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from orchestrator.pipeline.preparation.identity import fingerprint
from tests.support.environment import tool_environment
from tests.support.paths import PROJECT_ROOT


class TopologyEvaluationCliTests(unittest.TestCase):
    def test_variant_selection_separate_analysis_and_tamper_rejection(self):
        fixture = PROJECT_ROOT / "tests/fixtures/labeled/topology"
        labels = json.loads((fixture / "manifest.json").read_text())
        cases = [c for c in labels["cases"] if c["id"] == "quarkus-parallel"]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            corpus = root / "corpus"
            for case in cases:
                shutil.copytree(fixture / case["target"], corpus / case["target"])
            manifest = corpus / "manifest.json"
            manifest.write_text(json.dumps(labels | {"cases": cases}))
            before = fingerprint(corpus)

            def command(module, *arguments):
                return subprocess.run(
                    [sys.executable, "-m", module, *map(str, arguments)],
                    cwd=PROJECT_ROOT,
                    env=tool_environment(),
                    capture_output=True,
                    text=True,
                    timeout=150,
                )

            output = root / "comparison.json"
            result = command(
                "orchestrator.evaluation",
                "--manifest",
                manifest,
                "--compare-integrations",
                "--variant",
                "native",
                "--variant",
                "code2dfd",
                "--output",
                output,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            data = json.loads(output.read_text())
            self.assertEqual(data["schema_version"], 4)
            self.assertEqual(data["selected_variants"], ["native", "code2dfd"])
            self.assertEqual(fingerprint(corpus), before)
            row = data["variants"][1]["cases"][0]
            target = corpus / next(c["target"] for c in cases if c["id"] == row["id"])
            prepared = root / row["artifact"] / "prepared"
            result = command(
                "orchestrator.pipeline",
                "analyze",
                "--target",
                target,
                "--prepared",
                prepared,
                "--pillar",
                "logical",
                "--output",
                root / "logical",
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            report = json.loads((root / "logical/report.json").read_text())
            self.assertEqual(len(report["results"]), 12)
            self.assertEqual(report["preparation_fingerprint"], row["preparation_fingerprint"])
            module = prepared / "topology.json"
            module.write_text(module.read_text() + " ")
            result = command(
                "orchestrator.pipeline",
                "analyze",
                "--target",
                target,
                "--prepared",
                prepared,
                "--pillar",
                "logical",
                "--output",
                root / "forged",
            )
            self.assertEqual(result.returncode, 1)
            self.assertFalse((root / "forged").exists())
            unsupported = command(
                "orchestrator.evaluation",
                "--manifest",
                manifest,
                "--output",
                root / "ignored-labels.json",
            )
            self.assertEqual(unsupported.returncode, 1)
            self.assertIn("Topology labels require", unsupported.stderr)
            self.assertFalse((root / "ignored-labels.json").exists())
            for flags in (
                ("--variant", "native"),
                ("--compare-integrations", "--variant", "native", "--variant", "native"),
            ):
                result = command(
                    "orchestrator.evaluation",
                    "--manifest",
                    manifest,
                    "--output",
                    root / "invalid.json",
                    *flags,
                )
                self.assertEqual(result.returncode, 2)
                self.assertFalse((root / "invalid.json").exists())
