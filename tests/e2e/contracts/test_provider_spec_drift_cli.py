"""Generated selection cannot conceal current declared documentation in another process."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from orchestrator.pipeline.preparation.identity import fingerprint
from tests.support.environment import tool_environment
from tests.support.paths import PROJECT_ROOT


class ProviderDriftCliTests(unittest.TestCase):
    def test_both_frameworks_preserve_drift_and_reject_changed_inputs(self):
        for framework in ("spring", "quarkus"):
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary).resolve()
                target = root / "source"
                shutil.copytree(
                    PROJECT_ROOT
                    / "tests/fixtures/labeled/provider-drift"
                    / f"{framework}-undocumented",
                    target,
                )
                before = fingerprint(target)

                def command(stage, *arguments, target=target):
                    return subprocess.run(
                        [
                            sys.executable,
                            "-m",
                            "orchestrator.pipeline",
                            stage,
                            "--target",
                            str(target),
                            *arguments,
                        ],
                        cwd=PROJECT_ROOT,
                        env=tool_environment(),
                        capture_output=True,
                        text=True,
                        timeout=90,
                    )

                prepared = root / "prepared"
                result = command(
                    "prepare",
                    "--generate-openapi",
                    str(target / "generation.json"),
                    "--deployment-context",
                    str(target / "context.json"),
                    "--contract-source",
                    "generated",
                    "--output",
                    str(prepared),
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                result = command(
                    "analyze",
                    "--prepared",
                    str(prepared),
                    "--pillar",
                    "logical",
                    "--output",
                    str(root / "logical"),
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                report = json.loads((root / "logical/report.json").read_text())
                drift = next(
                    r for r in report["results"] if r["check_id"] == "contract.provider_spec_drift"
                )
                self.assertEqual(drift["status"], "WARNINGS")
                self.assertEqual(len(drift["violations"]), 1)
                self.assertFalse(report["coverage_complete"])
                self.assertEqual(fingerprint(target), before)
                spec = target / "producer/openapi.json"
                spec.write_text(spec.read_text() + " ")
                result = command(
                    "analyze",
                    "--prepared",
                    str(prepared),
                    "--pillar",
                    "logical",
                    "--output",
                    str(root / "stale"),
                )
                self.assertEqual(result.returncode, 1)
                self.assertFalse((root / "stale").exists())
