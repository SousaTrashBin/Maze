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
    def test_public_cli_without_output_uses_fresh_directories_outside_source(self):
        with tempfile.TemporaryDirectory(prefix="maze-default-output-") as temporary:
            root = Path(temporary)
            target = root / "source"
            shutil.copytree(FIXTURES / "labeled/integrations/spring-aligned-clean", target)
            original = {
                p.relative_to(target): p.read_bytes() for p in target.rglob("*") if p.is_file()
            }
            environment = tool_environment() | {
                "TMPDIR": str(root),
                "TMP": str(root),
                "TEMP": str(root),
            }
            outputs = []
            for _ in range(2):
                scanned = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "orchestrator.pipeline",
                        "run",
                        "--target",
                        str(target),
                        "--no-color",
                    ],
                    cwd=PROJECT_ROOT,
                    env=environment,
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                self.assertEqual(scanned.returncode, 0, scanned.stdout + scanned.stderr)
                fresh = set(root.glob("maze-reports-*")) - set(outputs)
                self.assertEqual(len(fresh), 1)
                output = fresh.pop()
                outputs.append(output)
                self.assertIn(output.name, scanned.stdout)
                payload = json.loads((output / "report.json").read_text())
                self.assertTrue(payload["analysis_complete"])
                self.assertTrue(payload["decision"]["allowed"])
                self.assertEqual(len(payload["reports"]), 3)
                self.assertEqual(len(payload["reports"][0]["results"]), 33)
                self.assertTrue((output / "report.txt").is_file())
                self.assertTrue((output / "summary.md").is_file())
            self.assertNotEqual(*outputs)
            self.assertTrue((outputs[0] / "report.json").is_file())
            self.assertEqual(
                {p.relative_to(target): p.read_bytes() for p in target.rglob("*") if p.is_file()},
                original,
            )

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
            values = dict(
                line.split("=", 1) for line in (root / "outputs").read_text().splitlines()
            )
            self.assertEqual(values["coverage-complete"], str(report["coverage_complete"]).lower())
            self.assertEqual(values["gate-allowed"], str(report["decision"]["allowed"]).lower())
            (directory / "reports/report.txt").unlink()
            incomplete_env = environment | {
                "GITHUB_OUTPUT": str(root / "missing-outputs"),
                "GITHUB_STEP_SUMMARY": str(root / "missing-summary"),
            }
            incomplete = subprocess.run(
                [sys.executable, "-m", "scripts.ci_action", "publish", str(directory)],
                cwd=PROJECT_ROOT,
                env=incomplete_env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(incomplete.returncode, 0, incomplete.stderr)
            values = dict(
                line.split("=", 1) for line in (root / "missing-outputs").read_text().splitlines()
            )
            for flag in ("analysis-complete", "coverage-complete", "gate-allowed"):
                self.assertEqual(values[flag], "false")
            self.assertIn("incomplete", (root / "missing-summary").read_text().lower())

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
            self.assertIn("Target folder not found.", result.stdout)
            summary = (root / "invocation/reports/summary.md").read_text()
            self.assertIn("Target folder not found.", summary)
            report = json.loads((root / "invocation/reports/report.json").read_text())
            self.assertFalse(report["analysis_complete"])
            self.assertFalse(report["decision"]["allowed"])
            self.assertTrue(report["decision"]["operational_failure"])
            publish_env = environment | {
                "GITHUB_OUTPUT": str(root / "outputs"),
                "GITHUB_STEP_SUMMARY": str(root / "step-summary"),
            }
            published = subprocess.run(
                [sys.executable, "-m", "scripts.ci_action", "publish", str(root / "invocation")],
                cwd=PROJECT_ROOT,
                env=publish_env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(published.returncode, 0, published.stderr)
            values = dict(
                line.split("=", 1) for line in (root / "outputs").read_text().splitlines()
            )
            self.assertEqual(values["analysis-complete"], "false")
            self.assertEqual(values["gate-allowed"], "false")

    def test_missing_energy_calibration_falls_back_gracefully_in_action(self):
        with tempfile.TemporaryDirectory(prefix="maze-action-cal-fallback-") as temporary:
            root = Path(temporary)
            target = root / "candidate"
            baseline = root / "baseline"
            shutil.copytree(FIXTURES / "energy/candidate", target)
            shutil.copytree(FIXTURES / "energy/baseline", baseline)
            directory = root / "invocation"
            environment = tool_environment() | {
                "GITHUB_WORKSPACE": str(root),
                "MAZE_TARGET": "candidate",
                "MAZE_BASELINE_PATH": "baseline",
                "MAZE_ENERGY_CALIBRATION": "missing-calibration.json",
                "GITHUB_OUTPUT": str(root / "outputs"),
                "GITHUB_STEP_SUMMARY": str(root / "step-summary"),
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
            energy = next(row for row in report["reports"] if row["pillar"] == "energy")
            self.assertEqual(energy["status"], "INCOMPLETE")
            self.assertIsNone(energy["metrics"])
            self.assertIn("Calibration profile ignored", energy["reason"] or "")
            self.assertTrue([v for res in energy["results"] for v in res["violations"]])
            values = dict(
                line.split("=", 1) for line in (root / "outputs").read_text().splitlines()
            )
            self.assertEqual(values["analysis-complete"], "true")
            self.assertEqual(values["gate-allowed"], "true")
            self.assertIn("Energy note:", (root / "step-summary").read_text())
