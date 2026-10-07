"""The public gate rejects incomplete inventories from an otherwise passing scan."""

import json
import subprocess
import sys
import unittest

from tests.support import PROJECT_ROOT, microservices, tool_environment


class GateInventoryCliTests(unittest.TestCase):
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

            run = command("run", "--target", target, "--output", output)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            report_path = output / "logical/report.json"
            original = json.loads(report_path.read_text())
            self.assertEqual(original["schema_version"], 2)
            self.assertEqual(len(original["results"]), 11)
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

