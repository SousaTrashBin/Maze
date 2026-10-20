"""The public gate rejects incomplete inventories from an otherwise passing scan."""

import json
import subprocess
import sys
import unittest

from tests.support.applications import microservices
from tests.support.environment import tool_environment
from tests.support.paths import PROJECT_ROOT


class GateInventoryCliTests(unittest.TestCase):
    def test_run_strict_coverage_matches_standalone_gate(self):
        with microservices() as target:
            output = target.parent / "strict-run"

            def command(*args):
                return subprocess.run(
                    [sys.executable, "-m", "orchestrator.pipeline", *map(str, args)],
                    cwd=PROJECT_ROOT,
                    env=tool_environment(),
                    capture_output=True,
                    text=True,
                    timeout=90,
                )

            result = command(
                "run",
                "--target",
                target,
                "--output",
                output,
                "--extraction-mode",
                "native",
                "--require-complete-coverage",
            )
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            decision = json.loads((output / "decision/unified.json").read_text())["decision"]
            expected = target.parent / "expected.json"
            expected.write_text(json.dumps({"local": "local"}))
            for strict in (False, True):
                gated_output = target.parent / f"gate-{strict}"
                gated = command(
                    "gate",
                    "--input",
                    output,
                    "--output",
                    gated_output,
                    "--expected",
                    expected,
                    *(["--require-complete-coverage"] if strict else []),
                )
                self.assertEqual(gated.returncode, int(strict), gated.stdout + gated.stderr)
                if strict:
                    self.assertEqual(
                        json.loads((gated_output / "unified.json").read_text())["decision"],
                        decision,
                    )

    def test_gate_rejects_missing_and_duplicate_checks_from_real_reports(self):
        with microservices() as target:
            output = target.parent / "reports"

            def command(*args):
                return subprocess.run(
                    [sys.executable, "-m", "orchestrator.pipeline", *map(str, args)],
                    cwd=PROJECT_ROOT,
                    env=tool_environment(),
                    capture_output=True,
                    text=True,
                    timeout=90,
                )

            run = command(
                "run", "--target", target, "--output", output, "--extraction-mode", "native"
            )
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            report_path = output / "logical/report.json"
            original = json.loads(report_path.read_text())
            self.assertEqual(original["schema_version"], 4)
            self.assertEqual(len(original["results"]), 12)
            expected = target.parent / "expected.json"
            expected.write_text(json.dumps({"local": "local"}))
            for mutation in ("missing", "duplicate"):
                report = json.loads(json.dumps(original))
                if mutation == "missing":
                    report["results"].pop()
                else:
                    report["results"][-1] = report["results"][0]
                report_path.write_text(json.dumps(report))
                gated = command(
                    "gate",
                    "--input",
                    output,
                    "--output",
                    target.parent / mutation,
                    "--expected",
                    expected,
                )
                self.assertEqual(gated.returncode, 1, gated.stdout + gated.stderr)
                decision = json.loads((target.parent / mutation / "unified.json").read_text())[
                    "decision"
                ]
                self.assertFalse(decision["allowed"])
                self.assertTrue(
                    any(
                        "missing" in reason.lower()
                        if mutation == "missing"
                        else "duplicate logical checks" in reason.lower()
                        for reason in decision["reasons"]
                    )
                )

    def test_gate_requires_custom_settings_used_by_real_analysis(self):
        with microservices() as target:
            output = target.parent / "reports"

            def command(*args):
                return subprocess.run(
                    [sys.executable, "-m", "orchestrator.pipeline", *map(str, args)],
                    cwd=PROJECT_ROOT,
                    env=tool_environment(),
                    capture_output=True,
                    text=True,
                    timeout=90,
                )

            run = command(
                "run",
                "--extraction-mode",
                "native",
                "--target",
                target,
                "--output",
                output,
                "--chain-length",
                7,
                "--hub-degree",
                9,
            )
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            report = json.loads((output / "logical/report.json").read_text())
            self.assertEqual(
                report["analysis_settings"],
                {
                    "schema_version": 1,
                    "logical_scope": "microservice_core",
                    "chain_length": 7,
                    "hub_degree": 9,
                },
            )
            expected = target.parent / "expected.json"
            expected.write_text(json.dumps({"local": "local"}))
            for label, flags, code in (
                ("defaults", (), 1),
                ("matching", ("--chain-length", 7, "--hub-degree", 9), 0),
                ("wrong", ("--chain-length", 7, "--hub-degree", 8), 1),
                (
                    "wrong-scope",
                    ("--chain-length", 7, "--hub-degree", 9, "--include-supporting-checks"),
                    1,
                ),
            ):
                with self.subTest(label=label):
                    gated = command(
                        "gate",
                        "--input",
                        output,
                        "--output",
                        target.parent / label,
                        "--expected",
                        expected,
                        *flags,
                    )
                    self.assertEqual(gated.returncode, code, gated.stdout + gated.stderr)
                    if code:
                        self.assertIn("Analysis settings differ from scan plan", gated.stdout)
