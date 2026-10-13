"""The opt-in pilot consumes portable facts and remains separate from pillar reports."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support.environment import tool_environment
from tests.support.paths import PROJECT_ROOT


class MicroFreshenerCliTests(unittest.TestCase):
    def test_prepare_pilot_and_changed_source_rejection(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            target = root / "source"
            shutil.copytree(
                PROJECT_ROOT / "tests/fixtures/labeled/cross-service/database-shared", target
            )

            def command(stage, *args):
                return subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "orchestrator.pipeline",
                        stage,
                        "--target",
                        str(target),
                        *args,
                    ],
                    cwd=PROJECT_ROOT,
                    env=tool_environment(),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )

            preparation = root / "prepared"
            result = command("prepare", "--output", str(preparation))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            result = command(
                "pilot-microfreshener",
                "--prepared",
                str(preparation),
                "--output",
                str(root / "pilot"),
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("excluded from CI gate evidence", result.stdout)
            data = json.loads((root / "pilot/microfreshener.json").read_text())
            self.assertEqual(data["comparison"]["matched"], 1)
            self.assertEqual(data["selected_detectors"], ["shared-persistency", "wobbly"])
            self.assertEqual(data["schema_version"], 2)
            self.assertEqual(data["kind"], "microfreshener_research_pilot")
            self.assertEqual(len(data["results"][0]["violations"]), 1)
            self.assertFalse((root / "pilot/report.json").exists())
            result = command(
                "pilot-microfreshener",
                "--prepared",
                str(preparation),
                "--output",
                str(target / "unsafe"),
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("outside candidate", result.stderr)
            result = command(
                "pilot-microfreshener",
                "--prepared",
                str(preparation),
                "--detector",
                "wobbly",
                "--output",
                str(root / "wobbly"),
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            selected = json.loads((root / "wobbly/microfreshener.json").read_text())
            self.assertEqual(selected["selected_detectors"], ["wobbly"])
            self.assertIsNone(selected["comparison"])
            (target / "consumer/src/main/resources/application.properties").write_text("changed")
            result = command(
                "pilot-microfreshener",
                "--prepared",
                str(preparation),
                "--output",
                str(root / "stale"),
            )
            self.assertEqual(result.returncode, 1)
            self.assertNotIn("Traceback", result.stderr)
            self.assertFalse((root / "stale").exists())
