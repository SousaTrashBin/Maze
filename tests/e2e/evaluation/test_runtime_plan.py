"""Planning an experiment must not spawn a runner, contact services or write output."""

import subprocess
import sys
import unittest

from tests.support.applications import microservices
from tests.support.environment import tool_environment
from tests.support.paths import PROJECT_ROOT


class RuntimePlanTests(unittest.TestCase):
    def test_runtime_cli_defaults_to_a_non_executing_plan(self):
        with microservices() as target:
            output = target.parent / "runtime-output"
            completed = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "orchestrator.evaluation.runtime",
                    "--source",
                    str(target),
                    "--revision",
                    "fixture",
                    "--schema",
                    str(target / "orders/src/main/resources/openapi.yaml"),
                    "--base-url",
                    "http://127.0.0.1:1",
                    "--output",
                    str(output),
                    "--environment",
                    "isolated-test",
                ],
                cwd=PROJECT_ROOT,
                env=tool_environment(),
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn('"execution_requested": false', completed.stdout)
            self.assertFalse(output.exists())
