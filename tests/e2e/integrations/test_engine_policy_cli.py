"""Both CLI defaults select research evidence without concealing bounded coverage."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support.environment import require_semgrep, tool_environment
from tests.support.paths import FIXTURES, PROJECT_ROOT


class EnginePolicyCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        require_semgrep()

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.target = self.root / "source"
        shutil.copytree(FIXTURES / "labeled/integrations/spring-stale-clean", self.target)

    def command(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, *arguments],
            cwd=PROJECT_ROOT,
            env=tool_environment(),
            capture_output=True,
            text=True,
            timeout=90,
        )

    def test_staged_defaults_persist_research_provenance_and_select_generated_provider(self):
        bundle, report = self.root / "prepared", self.root / "logical"
        result = self.command(
            "-m",
            "orchestrator.pipeline",
            "prepare",
            "--target",
            str(self.target),
            "--deployment-context",
            str(self.target / "context.json"),
            "--output",
            str(bundle),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        manifest = json.loads((bundle / "manifest.json").read_text())
        contracts = json.loads((bundle / "contracts.json").read_text())
        self.assertEqual(manifest["extraction_mode"], "research")
        self.assertEqual(contracts["contract_source"], "auto")
        architecture = json.loads((bundle / "architecture.json").read_text())["architecture"]
        self.assertTrue(architecture["revision"])
        generated = contracts["generated_contracts"]
        self.assertEqual(len(generated), 1)
        self.assertEqual(generated[0]["engine"], "autooas")
        self.assertEqual(generated[0]["selection"], "deployment")
        self.assertEqual(
            generated[0]["operations"],
            [
                {
                    "path": "/items",
                    "method": "GET",
                    "file": "producer/src/main/java/example/Provider.java",
                    "line": 4,
                    "declaring_type": "example.Provider",
                    "method_signature": "get()",
                }
            ],
        )
        self.assertIn("/legacy", contracts["specs"]["producer"]["paths"])
        result = self.command(
            "-m",
            "orchestrator.pipeline",
            "analyze",
            "--target",
            str(self.target),
            "--prepared",
            str(bundle),
            "--pillar",
            "logical",
            "--output",
            str(report),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        data = json.loads((report / "report.json").read_text())
        rest = next(r for r in data["results"] if r["check_id"] == "contract.rest_compatibility")
        self.assertFalse(rest["violations"])
        self.assertIn("Provider evidence: producer=autooas", rest["notes"])
        self.assertTrue(any("AutoOAS" in issue["detail"] for issue in rest["coverage"]))
        self.assertFalse(data["coverage_complete"])
        self.assertIn("Analysis: partial", result.stdout)

    def test_legacy_defaults_and_explicit_native_comparison_use_distinct_provider_sources(self):
        arguments = (
            "main.py",
            "--target",
            str(self.target),
            "--contract",
            "--deployment-context",
            str(self.target / "context.json"),
            "--view",
            "debug",
            "--no-color",
        )
        research = self.command(*arguments)
        self.assertEqual(research.returncode, 0, research.stdout + research.stderr)
        self.assertIn("Provider evidence: producer=autooas", research.stdout)
        self.assertIn("Analysis completeness: partial", research.stdout)
        self.assertNotIn("does not declare REST path /api/items", research.stdout)
        native = self.command(*arguments, "--extraction-mode", "native")
        self.assertEqual(native.returncode, 1, native.stdout + native.stderr)
        self.assertIn("Provider evidence: producer=declared", native.stdout)
        self.assertIn("does not declare REST path /api/items", native.stdout)

    def test_native_code2dfd_conflicts_are_rejected_by_both_clis(self):
        for arguments, expected in (
            (
                (
                    "-m",
                    "orchestrator.pipeline",
                    "prepare",
                    "--output",
                    str(self.root / "rejected"),
                ),
                1,
            ),
            (("main.py", "--graph", "--no-color"), 2),
        ):
            with self.subTest(cli=arguments):
                result = self.command(
                    *arguments,
                    "--target",
                    str(self.target),
                    "--extraction-mode",
                    "native",
                    "--code2dfd",
                )
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                self.assertIn("conflicts", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
        self.assertFalse((self.root / "rejected").exists())

    def test_legacy_infrastructure_only_does_not_acquire_research_engines(self):
        result = self.command(
            "-c",
            """
import runpy
import sys
from unittest.mock import patch
from orchestrator.core.tooling import toolchain

original = toolchain.tool_command
def infrastructure_command(name):
    assert name not in {"autooas", "code2dfd"}, name
    return original(name)

sys.argv = sys.argv[1:]
with patch.object(toolchain, "tool_command", infrastructure_command):
    runpy.run_path(sys.argv[0], run_name="__main__")
""",
            "main.py",
            "--target",
            str(self.target),
            "--infra",
            "--deployment-context",
            str(self.target / "context.json"),
            "--no-color",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("Provider evidence:", result.stdout)
