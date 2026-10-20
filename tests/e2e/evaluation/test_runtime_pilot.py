"""Frozen runtime controls must change one source contract and preserve their oracle."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree

from tests.support.paths import PROJECT_ROOT


class RuntimePilotFixtureTests(unittest.TestCase):
    def test_runner_defaults_to_plan_without_building_or_contacting_services(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "pilot"
            completed = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "orchestrator.evaluation.runtime.pilot",
                    "--output",
                    str(output),
                ],
                cwd=PROJECT_ROOT,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertFalse(json.loads(completed.stdout)["execution_requested"])
            self.assertEqual(len(json.loads(completed.stdout)["cases"]), 8)
            self.assertFalse(output.exists())

    def test_frozen_cases_preserve_independent_scalar_and_route_controls(self):
        fixtures = PROJECT_ROOT / "tests/fixtures/runtime"
        manifest = json.loads((fixtures / "manifest.json").read_text())
        self.assertEqual(manifest["seeds"], [42, 43, 44])
        self.assertEqual(manifest["repetitions"], 3)
        self.assertEqual(len({case["id"] for case in manifest["cases"]}), 8)
        for case in manifest["cases"]:
            with self.subTest(case=case["id"]), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / "source"
                shutil.copytree(fixtures / case["source"], root)
                if case["overlay"] is not None:
                    overlay = fixtures / case["overlay"]
                    self.assertEqual(len([p for p in overlay.rglob("*") if p.is_file()]), 1)
                    shutil.copytree(overlay, root, dirs_exist_ok=True)
                for pom in root.rglob("pom.xml"):
                    ElementTree.parse(pom)
                self.assertFalse(list(root.rglob("target")))
                oracle = json.loads((root / case["oracle"]).read_text())
                self.assertIn("/api/items", oracle["paths"])
                deployment = json.loads((root / case["deployment"]).read_text())
                self.assertEqual(
                    deployment["routes"],
                    [{"prefix": case["base_url"], "destination": "provider"}],
                )
                self.assertEqual(case["request"]["body"], {"value": "not-a-number"})
                request = (root / "provider/src/main/java/pilot/Request.java").read_text()
                response = (root / "consumer/src/main/java/pilot/Response.java").read_text()
                client_file = "Consumer.java" if case["framework"] == "spring" else "Client.java"
                client = (root / "consumer/src/main/java/pilot" / client_file).read_text()
                if case["id"].endswith("request-scalar-mismatch"):
                    self.assertIn("public Integer value", request)
                    self.assertEqual(
                        case["expected"]["status"],
                        400 if case["framework"] == "spring" else 500,
                    )
                else:
                    self.assertIn("public String value", request)
                if case["id"].endswith("response-scalar-mismatch"):
                    self.assertIn("public Integer value", response)
                    self.assertEqual(case["expected"]["status"], 200)
                    self.assertFalse(case["expected"]["decoded"])
                else:
                    self.assertIn("public String value", response)
                if case["id"].endswith("route-prefix-mismatch"):
                    self.assertNotIn("/api/items", client)
                    self.assertEqual(case["expected"]["status"], 404)
                else:
                    self.assertIn("/api/items", client)
                self.assertEqual(
                    case["expected"]["decoded"], case["expected"]["consumer_exit"] == 0
                )
