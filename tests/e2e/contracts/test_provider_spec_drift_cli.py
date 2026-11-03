"""Source provider evidence cannot conceal independent declared documentation."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from orchestrator.core.source import source_identity
from tests.support.environment import tool_environment
from tests.support.paths import PROJECT_ROOT


class ProviderDriftCliTests(unittest.TestCase):
    def test_both_frameworks_preserve_drift_and_capture_fresh_inputs(self):
        for framework in ("spring", "quarkus"):
            with self.subTest(framework=framework), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                target = root / "source"
                shutil.copytree(
                    PROJECT_ROOT
                    / "tests/fixtures/labeled/provider-drift"
                    / f"{framework}-undocumented",
                    target,
                )
                before = source_identity(target)

                def run(output, target=target):
                    result = subprocess.run(
                        [
                            sys.executable,
                            "-m",
                            "orchestrator.pipeline",
                            "run",
                            "--target",
                            str(target),
                            "--deployment-context",
                            str(target / "context.json"),
                            "--output",
                            str(output),
                        ],
                        cwd=PROJECT_ROOT,
                        env=tool_environment(),
                        capture_output=True,
                        text=True,
                        timeout=90,
                    )
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    data = json.loads((output / "report.json").read_text())
                    self.assertEqual(data["policy_mode"], "enforce")
                    self.assertTrue(data["analysis_complete"])
                    self.assertTrue(data["decision"]["allowed"])
                    self.assertFalse(data["decision"]["operational_failure"])
                    self.assertEqual(
                        {path.name for path in output.iterdir()},
                        {"report.json", "report.txt", "summary.md"},
                    )
                    report = next(item for item in data["reports"] if item["pillar"] == "logical")
                    drift = next(
                        check
                        for check in report["results"]
                        if check["check_id"] == "contract.provider_spec_drift"
                    )
                    self.assertEqual(drift["status"], "WARNINGS")
                    self.assertEqual(len(drift["violations"]), 1)
                    self.assertFalse(report["coverage_complete"])
                    self.assertFalse((output / "prepared").exists())
                    return report

                first = run(root / "first")
                self.assertEqual(source_identity(target), before)
                spec = target / "producer/openapi.json"
                spec.write_text(spec.read_text() + " ")
                second = run(root / "second")
                self.assertNotEqual(first["source_fingerprint"], second["source_fingerprint"])
