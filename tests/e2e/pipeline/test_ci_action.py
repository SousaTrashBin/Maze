"""Exercise the consumer adapter with real scanners and isolated Git checkouts."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support.environment import tool_environment
from tests.support.paths import FIXTURES, PROJECT_ROOT


class ConsumerActionTests(unittest.TestCase):
    def test_native_research_blocked_and_startup_failure_outputs(self):
        with tempfile.TemporaryDirectory(prefix="maze-consumer-") as temporary:
            root = Path(temporary).resolve()
            for mode, fixture, manifest, strict, expected, complete in (
                ("native", "microservices", "", False, 0, True),
                ("native", "microservices", "", True, 1, True),
                ("native", "labeled/rest-broken", "", False, 1, True),
                ("research", "microservices", "", False, 1, False),
                (
                    "research",
                    "labeled/integrations/spring-aligned-clean",
                    "context.json",
                    False,
                    0,
                    True,
                ),
                ("native", "microservices", "absent.json", False, 1, False),
            ):
                with self.subTest(mode=mode, strict=strict, manifest=manifest):
                    case = root / f"case-{len(list(root.iterdir()))}"
                    target = case / "consumer"
                    shutil.copytree(FIXTURES / fixture, target)
                    for args in (
                        ("init", "-q"),
                        ("config", "user.email", "fixture@example.invalid"),
                        ("config", "user.name", "Fixture"),
                        ("add", "."),
                        ("-c", "core.hooksPath=/dev/null", "commit", "-qm", "Fixture"),
                    ):
                        subprocess.run(["git", "-C", str(target), *args], check=True)
                    directory = case / "invocation"
                    (directory / "reports").mkdir(parents=True)
                    environment = tool_environment() | {
                        "GITHUB_WORKSPACE": str(target),
                        "GITHUB_SHA": "unrelated-event-sha",
                        "GITHUB_OUTPUT": str(case / "outputs"),
                        "GITHUB_STEP_SUMMARY": str(case / "summary"),
                        "MAZE_EXTRACTION_MODE": mode,
                        "MAZE_SAMPLE": "consumer-control",
                        "MAZE_DEPLOYMENT_CONTEXT": manifest,
                        "MAZE_REQUIRE_COMPLETE_COVERAGE": str(strict).lower(),
                        "MAZE_STEP_OUTCOMES": "pipeline=failure"
                        if expected
                        else "pipeline=success",
                    }

                    def phase(name, directory=directory, environment=environment):
                        return subprocess.run(
                            [sys.executable, "-m", "scripts.ci_action", name, str(directory)],
                            cwd=PROJECT_ROOT,
                            env=environment,
                            capture_output=True,
                            text=True,
                            timeout=120,
                        )

                    prepared = phase("prepare")
                    if manifest == "absent.json":
                        self.assertEqual(prepared.returncode, 1)
                    else:
                        self.assertEqual(prepared.returncode, 0, prepared.stderr)
                        analyzed = phase("run")
                        self.assertEqual(analyzed.returncode, expected, analyzed.stderr)
                    published = phase("publish")
                    self.assertEqual(published.returncode, 0, published.stderr)
                    outputs = dict(
                        line.split("=", 1) for line in (case / "outputs").read_text().splitlines()
                    )
                    self.assertEqual(outputs["gate-allowed"], str(not expected).lower())
                    self.assertEqual(outputs["analysis-complete"], str(complete).lower())
                    summary = (case / "summary").read_text()
                    if manifest == "absent.json":
                        self.assertIn("Integration failed", summary)
                        self.assertTrue((directory / "reports/integration-errors.txt").is_file())
                    else:
                        logical = json.loads(
                            (directory / "reports/logical/report.json").read_text()
                        )
                        if fixture == "labeled/rest-broken":
                            self.assertEqual(logical["status"], "FAILED")
                            self.assertGreater(logical["errors"], 0)
                        if not complete:
                            self.assertEqual(logical["status"], "INCOMPLETE")
                        self.assertLess(
                            summary.index("# Unified static gate"),
                            summary.index("## consumer-control: logical"),
                        )
                        self.assertIn("NOT_IMPLEMENTED", summary)
                        for pillar in ("security", "energy"):
                            report = json.loads(
                                (directory / f"reports/{pillar}/report.json").read_text()
                            )
                            self.assertIsNone(report["metrics"])
                        revision = subprocess.check_output(
                            ["git", "-C", str(target), "rev-parse", "HEAD"], text=True
                        ).strip()
                        self.assertEqual(outputs["source-revision"], revision)
                        self.assertFalse((target / "reports").exists())
