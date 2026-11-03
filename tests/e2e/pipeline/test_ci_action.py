"""Run the public source detector through its thin Action adapter."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support.environment import tool_environment
from tests.support.paths import FIXTURES, PROJECT_ROOT


class ConsumerActionTests(unittest.TestCase):
    def test_real_source_scan_keeps_target_untouched_and_publishes_three_pillars(self):
        with tempfile.TemporaryDirectory(prefix="maze-action-") as temporary:
            root = Path(temporary)
            target = root / "source"
            shutil.copytree(FIXTURES / "labeled/integrations/spring-aligned-clean", target)
            marker = root / "target-executed"
            (target / "mvnw").write_text(f"#!/bin/sh\ntouch '{marker}'\n")
            original = {
                p.relative_to(target): p.read_bytes() for p in target.rglob("*") if p.is_file()
            }
            directory = root / "invocation"
            environment = tool_environment() | {
                "GITHUB_WORKSPACE": str(target),
                "GITHUB_OUTPUT": str(root / "outputs"),
                "GITHUB_STEP_SUMMARY": str(root / "summary"),
                "MAZE_DEPLOYMENT_CONTEXT": "context.json",
            }
            scanned = subprocess.run(
                [sys.executable, "-m", "scripts.ci_action", "run", str(directory)],
                cwd=PROJECT_ROOT,
                env=environment,
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(scanned.returncode, 0, scanned.stdout + scanned.stderr)
            published = subprocess.run(
                [sys.executable, "-m", "scripts.ci_action", "publish", str(directory)],
                cwd=PROJECT_ROOT,
                env=environment,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(published.returncode, 0, published.stderr)
            report = json.loads((directory / "reports/report.json").read_text())
            self.assertEqual(
                {r["pillar"] for r in report["reports"]}, {"logical", "security", "energy"}
            )
            self.assertTrue(report["analysis_complete"])
            self.assertTrue(report["decision"]["allowed"])
            self.assertFalse(marker.exists())
            self.assertEqual(
                {p.relative_to(target): p.read_bytes() for p in target.rglob("*") if p.is_file()},
                original,
            )
            self.assertIn("analysis-complete=true", (root / "outputs").read_text())

    def test_ingestion_failure_still_fails_report_mode_and_writes_safe_reports(self):
        with tempfile.TemporaryDirectory(prefix="maze-action-failure-") as temporary:
            root = Path(temporary)
            environment = os.environ | {
                "GITHUB_WORKSPACE": str(root),
                "MAZE_TARGET": "missing",
                "MAZE_POLICY_MODE": "report",
            }
            result = subprocess.run(
                [sys.executable, "-m", "scripts.ci_action", "run", str(root / "invocation")],
                cwd=PROJECT_ROOT,
                env=environment,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            report = json.loads((root / "invocation/reports/report.json").read_text())
            self.assertFalse(report["analysis_complete"])
            self.assertFalse(report["decision"]["allowed"])
            self.assertTrue(report["decision"]["operational_failure"])
