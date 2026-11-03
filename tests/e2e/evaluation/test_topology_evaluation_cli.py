"""Static topology labels run through the one evaluation command."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support.environment import tool_environment
from tests.support.paths import PROJECT_ROOT


class TopologyEvaluationCliTests(unittest.TestCase):
    def test_fixed_stack_emits_recovery_evidence_without_prepared_bundles(self):
        fixture = PROJECT_ROOT / "tests/fixtures/labeled/topology"
        labels = json.loads((fixture / "manifest.json").read_text())
        cases = [case for case in labels["cases"] if case["id"] == "quarkus-parallel"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            corpus = root / "corpus"
            for case in cases:
                shutil.copytree(fixture / case["target"], corpus / case["target"])
            manifest = corpus / "manifest.json"
            manifest.write_text(json.dumps(labels | {"cases": cases}))
            output = root / "report.json"
            command = [
                sys.executable,
                "-m",
                "orchestrator.evaluation",
                "--manifest",
                str(manifest),
                "--output",
                str(output),
            ]
            result = subprocess.run(
                command,
                cwd=PROJECT_ROOT,
                env=tool_environment(),
                capture_output=True,
                text=True,
                timeout=180,
            )
            self.assertIn(result.returncode, (0, 1), result.stderr)
            data = json.loads(output.read_text())
            self.assertEqual(data["schema_version"], 3)
            self.assertNotIn("variants", data)
            self.assertIn("recovery_counts", data)
            self.assertIsNotNone(data["cases"][0]["topology"])
            self.assertFalse(list(root.rglob("prepared*")))
            result = subprocess.run(
                [*command, "--variant", "native"],
                cwd=PROJECT_ROOT,
                env=tool_environment(),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 2)
