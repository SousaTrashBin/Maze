"""The Action forwards the public CLI and publishes failures without accepting them."""

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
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
                ("MAZE_BASELINE_PATH", "missing"),
                ("MAZE_ENERGY_CALIBRATION", "../outside"),
                ("MAZE_CHAIN_LENGTH", "1"),
                ("MAZE_HUB_DEGREE", "0"),
                ("MAZE_POLICY_MODE", "accept"),
                ("MAZE_VIEW", "silent"),
            ):
                with (
                    self.subTest(variable=variable),
                    patch.dict(
                        os.environ, {"GITHUB_WORKSPACE": str(root), variable: value}, clear=True
                    ),
                    self.assertRaises(ValueError),
                ):
                    ci_action.arguments(root / "invocation")
            baseline = root / "baseline"
            baseline.mkdir()
            calibration = root / "calibration-profile.json"
            calibration.write_text("{}")
            with patch.dict(
                os.environ,
                {
                    "GITHUB_WORKSPACE": str(root),
                    "MAZE_BASELINE_PATH": "baseline",
                    "MAZE_ENERGY_CALIBRATION": "calibration-profile.json",
                },
                clear=True,
            ):
                forwarded = ci_action.arguments(root / "invocation")
            self.assertEqual(forwarded[forwarded.index("--baseline") + 1], str(baseline.resolve()))
            self.assertEqual(
                forwarded[forwarded.index("--energy-calibration") + 1],
                str(calibration.resolve()),
            )
            missing_calibration = root / "missing-calibration.json"
            with patch.dict(
                os.environ,
                {
                    "GITHUB_WORKSPACE": str(root),
                    "MAZE_ENERGY_CALIBRATION": "missing-calibration.json",
                },
                clear=True,
            ):
                forwarded_missing = ci_action.arguments(root / "invocation")
            self.assertEqual(
                forwarded_missing[forwarded_missing.index("--energy-calibration") + 1],
                str(missing_calibration.resolve()),
            )

    def test_action_prints_safe_input_validation_message(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(os.environ, {"GITHUB_WORKSPACE": temporary, "MAZE_VIEW": "private-value"}),
            patch("sys.argv", ["ci_action", "run", str(Path(temporary) / "invocation")]),
            redirect_stderr(StringIO()) as errors,
        ):
            self.assertEqual(ci_action.main(), 1)
        self.assertEqual(
            errors.getvalue(), "MAZE: MAZE_VIEW must be one of overview, detailed, debug.\n"
        )

    def test_digest_step_ignores_the_caller_hashlib_module(self):
        import yaml

        action = yaml.safe_load((ci_action.ROOT / "action.yml").read_text())
        step = next(step for step in action["runs"]["steps"] if step.get("id") == "caches")
        digest = next(line for line in step["run"].splitlines() if line.startswith("digest="))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "hashlib.py").write_text(
                'raise RuntimeError("The caller module must not load")'
            )
            result = subprocess.run(
                ["bash", "-ec", digest + '\nprintf "%s" "$digest"'],
                cwd=root,
                env={**os.environ, "MAZE_ACTION_PATH": str(ci_action.ROOT)},
                capture_output=True,
                text=True,
                check=True,
            )
        self.assertEqual(
            result.stdout,
            hashlib.sha256((ci_action.ROOT / "toolchain.lock.json").read_bytes()).hexdigest(),
        )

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
                self.assertIn("| Security | Unavailable |", (directory / "summary").read_text())

    def test_missing_or_malformed_reports_publish_false_outputs(self):
        for payload in (None, {"schema_version": 1}, ["not a report"], "corrupt-summary"):
            with self.subTest(payload=payload), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                (root / "reports").mkdir()
                if payload is None:
                    (root / "reports/summary.md").write_text(
                        "# MAZE setup did not finish\n\nOriginal setup diagnostics.\n"
                    )
                if payload == "corrupt-summary":
                    (root / "reports/summary.md").write_bytes(b"private-invalid-summary\xff")
                elif payload is not None:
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
                if payload is None:
                    self.assertIn("Original setup diagnostics.", (root / "summary").read_text())

    def test_incomplete_final_artifact_sets_never_publish_true_outputs(self):
        for missing in ("report.json", "report.txt", "summary.md", "pillar-identities"):
            with self.subTest(missing=missing), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                original = reports()
                write_report(
                    original,
                    DecisionPolicy().evaluate(original),
                    root / "reports",
                    target_name="fixture",
                )
                if missing == "pillar-identities":
                    path = root / "reports/report.json"
                    data = json.loads(path.read_text())
                    data["reports"][1]["pillar"] = "logical"
                    path.write_text(json.dumps(data))
                else:
                    (root / "reports" / missing).unlink()
                with patch.dict(
                    os.environ,
                    {
                        "GITHUB_OUTPUT": str(root / "outputs"),
                        "GITHUB_STEP_SUMMARY": str(root / "step-summary"),
                    },
                    clear=True,
                ):
                    ci_action.publish(root)
                values = dict(
                    line.split("=", 1) for line in (root / "outputs").read_text().splitlines()
                )
                for flag in ("analysis-complete", "coverage-complete", "gate-allowed"):
                    self.assertEqual(values[flag], "false")
                self.assertEqual(values["source-revision"], "unavailable")
                self.assertIn("incomplete", (root / "step-summary").read_text().lower())

    def test_summary_io_failure_keeps_false_outputs_and_operational_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            original = reports()
            write_report(
                original,
                DecisionPolicy().evaluate(original),
                root / "reports",
                target_name="fixture",
            )
            read, write = Path.read_text, Path.write_text

            def read_failure(path, *args, **kwargs):
                if path.name == "summary.md":
                    raise PermissionError("private-summary-secret")
                return read(path, *args, **kwargs)

            def write_failure(path, *args, **kwargs):
                if path.name == "summary.md":
                    raise PermissionError("private-summary-secret")
                return write(path, *args, **kwargs)

            with (
                patch.dict(
                    os.environ,
                    {
                        "GITHUB_OUTPUT": str(root / "outputs"),
                        "GITHUB_STEP_SUMMARY": str(root / "step-summary"),
                    },
                    clear=True,
                ),
                patch.object(Path, "read_text", read_failure),
                patch.object(Path, "write_text", write_failure),
            ):
                self.assertEqual(ci_action.publish(root), 1)
            values = (root / "outputs").read_text()
            for flag in ("analysis-complete", "coverage-complete", "gate-allowed"):
                self.assertIn(flag + "=false", values)
            summary = (root / "step-summary").read_text()
            self.assertIn("incomplete", summary.lower())
            self.assertNotIn("private-summary-secret", summary)

    def test_reused_invocation_is_rejected_without_overwriting_or_running(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            invocation = root / "invocation"
            original = reports()
            write_report(
                original,
                DecisionPolicy().evaluate(original),
                invocation / "reports",
                target_name="fixture",
            )
            before = {p.name: p.read_bytes() for p in (invocation / "reports").iterdir()}
            with (
                patch.dict(os.environ, {"GITHUB_WORKSPACE": str(root)}, clear=True),
                patch("scripts.ci_action.subprocess.run") as command,
            ):
                with self.assertRaises(FileExistsError):
                    ci_action.run(invocation)
            command.assert_not_called()
            self.assertEqual(
                {p.name: p.read_bytes() for p in (invocation / "reports").iterdir()}, before
            )

    def test_github_output_write_failure_fails_and_action_booleans_require_success(self):
        from unittest.mock import MagicMock

        import yaml

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            original = reports()
            write_report(
                original,
                DecisionPolicy().evaluate(original),
                root / "reports",
                target_name="fixture",
            )
            channel = MagicMock()
            channel.__enter__.return_value = channel
            channel.write.side_effect = [None, None, OSError("private-output-secret")]
            open_file = Path.open

            def failed_output(path, *args, **kwargs):
                return channel if path == root / "outputs" else open_file(path, *args, **kwargs)

            with (
                patch.dict(os.environ, {"GITHUB_OUTPUT": str(root / "outputs")}, clear=True),
                patch("sys.argv", ["ci_action", "publish", str(root)]),
                patch.object(Path, "open", failed_output),
            ):
                self.assertEqual(ci_action.main(), 1)
            self.assertIn(
                "analysis-complete=true", "".join(c.args[0] for c in channel.write.call_args_list)
            )
        action = yaml.safe_load((ci_action.ROOT / "action.yml").read_text())
        for flag in ("analysis-complete", "coverage-complete", "gate-allowed"):
            self.assertEqual(
                action["outputs"][flag]["value"],
                "${{ steps.publish.outcome == 'success' && steps.publish.outputs['"
                + flag
                + "'] == 'true' }}",
            )

    def test_evaluation_output_is_initialized_before_setup_and_upload_is_bounded(self):
        import yaml

        workflow = yaml.safe_load((ci_action.ROOT / ".github/workflows/evaluation.yml").read_text())
        steps = workflow["jobs"]["labeled"]["steps"]
        initialize = next(step for step in steps if step.get("id") == "evaluation-output")
        setup = next(step for step in steps if step.get("run") == "make setup")
        self.assertLess(steps.index(initialize), steps.index(setup))
        upload = next(
            step for step in steps if step.get("uses", "").startswith("actions/upload-artifact@")
        )
        self.assertEqual(upload["if"], "always() && env.EVALUATION_OUTPUT != ''")
        with tempfile.TemporaryDirectory(prefix="maze workflow-") as temporary:
            root = Path(temporary).resolve()
            environment = root / "github-env"
            result = subprocess.run(
                ["bash", "-e", "-c", initialize["run"]],
                cwd=root,
                env=os.environ | {"RUNNER_TEMP": str(root), "GITHUB_ENV": str(environment)},
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            values = dict(line.split("=", 1) for line in environment.read_text().splitlines())
            output = Path(values["EVALUATION_OUTPUT"])
            self.assertTrue(output.is_relative_to(root))
            self.assertNotEqual(output, root)
            self.assertTrue(output.is_dir())
            self.assertTrue((output / "README.md").is_file())
            self.assertFalse((output / "results.json").exists())
            upload_path = upload["with"]["path"].replace(
                "${{ env.EVALUATION_OUTPUT }}", str(output)
            )
            self.assertEqual(Path(upload_path), output)
