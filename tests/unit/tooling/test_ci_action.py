"""The Action forwards the public CLI and publishes failures without accepting them."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.pipeline.policy import DecisionPolicy
from orchestrator.pipeline.reporting import write_report
from scripts import ci_action
from tests.support.reports import reports


class ActionTests(unittest.TestCase):
    def test_one_subprocess_uses_source_command_and_default_enforcement(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "checkout"
            target.mkdir()
            environment = {"GITHUB_WORKSPACE": str(target)}
            with (
                patch.dict(os.environ, environment, clear=True),
                patch("scripts.ci_action.subprocess.run") as run,
            ):
                run.return_value.returncode = 1
                self.assertEqual(ci_action.run(root / "invocation"), 1)
            command = run.call_args.args[0]
            self.assertEqual(command[1:4], ["-m", "orchestrator.pipeline", "run"])
            self.assertEqual(command[command.index("--target") + 1], str(target.resolve()))
            self.assertEqual(command[command.index("--policy-mode") + 1], "enforce")
            self.assertNotIn("prepare", command)
            self.assertNotIn("--extraction-mode", command)
            self.assertTrue((root / "invocation/reports/summary.md").is_file())

    def test_inputs_reject_path_escape_invalid_flags_and_thresholds(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for variable, value in (
                ("MAZE_TARGET", "../outside"),
                ("MAZE_BASELINE_PATH", "../outside"),
                ("MAZE_CHAIN_LENGTH", "1"),
                ("MAZE_HUB_DEGREE", "0"),
                ("MAZE_POLICY_MODE", "accept"),
                ("MAZE_VIEW", "silent"),
                ("MAZE_INCLUDE_SUPPORTING_CHECKS", "yes"),
            ):
                with (
                    self.subTest(variable=variable),
                    patch.dict(
                        os.environ, {"GITHUB_WORKSPACE": str(root), variable: value}, clear=True
                    ),
                    self.assertRaises(ValueError),
                ):
                    ci_action.arguments(root / "invocation")

    def test_publication_preserves_complete_blocked_and_partial_outcomes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for failure in (None, "Scanner failed"):
                directory = root / ("incomplete" if failure else "complete")
                original = reports(failure=failure)
                decision = DecisionPolicy().evaluate(original)
                write_report(original, decision, directory / "reports", target_name="fixture")
                with patch.dict(
                    os.environ,
                    {
                        "GITHUB_OUTPUT": str(directory / "outputs"),
                        "GITHUB_STEP_SUMMARY": str(directory / "summary"),
                    },
                    clear=True,
                ):
                    ci_action.publish(directory)
                values = dict(
                    line.split("=", 1) for line in (directory / "outputs").read_text().splitlines()
                )
                self.assertEqual(values["analysis-complete"], str(failure is None).lower())
                self.assertEqual(values["gate-allowed"], str(decision.allowed).lower())
                self.assertIn("NOT_IMPLEMENTED", (directory / "summary").read_text())

    def test_missing_or_malformed_reports_publish_false_outputs(self):
        for payload in (None, {"schema_version": 1}, ["not a report"]):
            with self.subTest(payload=payload), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                (root / "reports").mkdir()
                if payload is not None:
                    (root / "reports/report.json").write_text(json.dumps(payload))
                with patch.dict(
                    os.environ,
                    {
                        "GITHUB_OUTPUT": str(root / "outputs"),
                        "GITHUB_STEP_SUMMARY": str(root / "summary"),
                    },
                    clear=True,
                ):
                    ci_action.publish(root)
                output = (root / "outputs").read_text()
                self.assertIn("analysis-complete=false", output)
                self.assertIn("gate-allowed=false", output)
                self.assertIn("incomplete", (root / "summary").read_text())
