"""The source-only CLI reports qualified topology without exporting replay bundles."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support.applications import code2dfd_subject
from tests.support.environment import tool_environment
from tests.support.paths import PROJECT_ROOT


class Code2DFDCliTests(unittest.TestCase):
    def test_run_uses_source_topology_and_publishes_three_pillars(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            target = root / "source"
            code2dfd_subject(target)
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "orchestrator.pipeline",
                    "run",
                    "--target",
                    str(target),
                    "--output",
                    str(root / "reports"),
                    "--no-color",
                ],
                cwd=PROJECT_ROOT,
                env=os.environ | tool_environment(),
                capture_output=True,
                text=True,
                timeout=180,
            )
            report = json.loads((root / "reports/report.json").read_text())
            self.assertEqual(
                {p["pillar"] for p in report["reports"]}, {"logical", "security", "energy"}
            )
            logical = next(p for p in report["reports"] if p["pillar"] == "logical")
            self.assertNotEqual(logical["status"], "INCOMPLETE", result.stdout + result.stderr)
            self.assertEqual(len(logical["results"]), 33)
            self.assertIn("code2dfd", report["tool_versions"])
            self.assertFalse(list(target.rglob("*.class")))
            self.assertFalse((root / "reports/manifest.json").exists())
