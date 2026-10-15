"""Source-only provider generation feeds analysis in separate CLI processes."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support.applications import autooas_subject as subject
from tests.support.environment import tool_environment
from tests.support.paths import PROJECT_ROOT


class AutoOasCliTests(unittest.TestCase):
    def test_prepare_and_analysis_use_both_frameworks(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "source"
            manifest = subject(target)
            bundle, report = root / "prepared", root / "logical"
            commands = (
                (
                    [
                        "-m",
                        "orchestrator.pipeline",
                        "prepare",
                        "--target",
                        str(target),
                        "--generate-openapi",
                        str(manifest),
                        "--contract-source",
                        "generated",
                        "--code2dfd",
                        "--output",
                        str(bundle),
                    ],
                    0,
                ),
                (
                    [
                        "-m",
                        "orchestrator.pipeline",
                        "analyze",
                        "--target",
                        str(target),
                        "--prepared",
                        str(bundle),
                        "--pillar",
                        "logical",
                        "--output",
                        str(report),
                    ],
                    1,
                ),
            )
            for arguments, expected in commands:
                result = subprocess.run(
                    [sys.executable, *arguments],
                    cwd=PROJECT_ROOT,
                    env=tool_environment(),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
            contracts = json.loads((bundle / "contracts.json").read_text())["generated_contracts"]
            self.assertEqual({c["framework"] for c in contracts}, {"spring", "quarkus"})
            self.assertEqual({c["engine"] for c in contracts}, {"autooas"})
            data = json.loads((report / "report.json").read_text())
            rest = next(
                r for r in data["results"] if r["check_id"] == "contract.rest_compatibility"
            )
            self.assertTrue(any("/missing" in v["issue"] for v in rest["violations"]))
            self.assertFalse(data["coverage_complete"])
