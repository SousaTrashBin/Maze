"""The single CLI reuses source provider facts from both frameworks."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support.applications import autooas_subject
from tests.support.environment import tool_environment
from tests.support.paths import PROJECT_ROOT


class AutoOasCliTests(unittest.TestCase):
    def test_provider_engine_failure_stays_operational_in_report_mode(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            target = root / "source"
            autooas_subject(target)
            resource = target / "spring/src/main/java/example/Resource.java"
            resource.write_text(
                resource.read_text().replace(
                    "@RestController",
                    '@org.springframework.boot.autoconfigure.condition.ConditionalOnProperty(name="enabled")\n'
                    "@RestController",
                )
            )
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
                    "--policy-mode",
                    "report",
                    "--no-color",
                ],
                cwd=PROJECT_ROOT,
                env=os.environ | tool_environment(),
                capture_output=True,
                text=True,
                timeout=180,
            )
            report = json.loads((root / "reports/report.json").read_text())
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertFalse(report["analysis_complete"])
            self.assertTrue(report["decision"]["operational_failure"])
            logical = next(p for p in report["reports"] if p["pillar"] == "logical")
            self.assertEqual(logical["status"], "INCOMPLETE")
            self.assertIn("Provider extraction failed", logical["reason"])

    def test_run_reports_both_frameworks_without_target_builds(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            target = root / "source"
            autooas_subject(target)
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
            logical = next(p for p in report["reports"] if p["pillar"] == "logical")
            self.assertEqual(logical["status"], "FAILED", result.stdout + result.stderr)
            rest = next(
                r for r in logical["results"] if r["check_id"] == "contract.rest_compatibility"
            )
            issues = " ".join(v["issue"] for v in rest["violations"])
            self.assertIn("spring", issues)
            self.assertIn("quarkus", issues)
            self.assertEqual(result.returncode, 1)
            self.assertFalse(list(target.rglob("*.class")))
            self.assertEqual(
                {p.name for p in (root / "reports").iterdir()},
                {"report.json", "report.txt", "summary.md"},
            )
