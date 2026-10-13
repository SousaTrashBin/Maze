"""A successful process without valid experiment reports is incomplete evidence."""

import json
import subprocess
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from orchestrator.evaluation.runtime.experiment import main
from tests.support.applications import microservices


class RuntimeEvidenceTests(unittest.TestCase):
    def run_experiment(
        self, report: str | None, runner_exit: int = 0
    ) -> tuple[int, dict[str, Any]]:
        with microservices() as target:
            output = target.parent / "runtime-evidence"
            argv = [
                "runtime",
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
                "unit-test",
                "--repetitions",
                "1",
                "--execute",
            ]

            def runner(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
                if report is not None:
                    report_path = Path(command[command.index("--report-junit-path") + 1])
                    report_path.write_text(report)
                return subprocess.CompletedProcess(command, runner_exit, b"", b"")

            with (
                patch("sys.argv", argv),
                patch(
                    "orchestrator.evaluation.runtime.experiment.shutil.which",
                    return_value="analyzer-probe",
                ),
                patch(
                    "orchestrator.evaluation.runtime.experiment.subprocess.run",
                    side_effect=runner,
                ),
                patch("orchestrator.evaluation.runtime.experiment.version", return_value="test"),
                patch(
                    "orchestrator.evaluation.runtime.experiment.platform.platform",
                    return_value="unit-test",
                ),
            ):
                exit_code = main()
            evidence = json.loads((output / "runtime.json").read_text())
            return exit_code, evidence["runs"][0]

    def test_missing_junit_fails_closed_even_when_runner_exit_is_zero(self):
        exit_code, run = self.run_experiment(None)
        self.assertEqual(exit_code, 1)
        self.assertEqual(run["status"], "incomplete")
        self.assertIn("missing", run["reason"])

    def test_junit_requires_consistent_counts_and_executed_cases(self):
        passing = '<testcase name="endpoint"/>'
        skipped = '<testcase name="endpoint"><skipped/></testcase>'
        failure = '<testcase name="endpoint"><failure/></testcase>'
        error = '<testcase name="endpoint"><error/></testcase>'
        for label, report, runner_exit, expected_status, reason in (
            ("zero cases", '<testsuite tests="0" errors="0"/>', 0, "incomplete", "no test cases"),
            (
                "all skipped",
                f'<testsuite tests="1" skipped="1">{skipped}</testsuite>',
                0,
                "incomplete",
                "non-skipped",
            ),
            (
                "inconsistent tests",
                f'<testsuite tests="0">{passing}</testsuite>',
                0,
                "incomplete",
                "tests count",
            ),
            (
                "inconsistent failures",
                f'<testsuite tests="1" failures="1">{passing}</testsuite>',
                0,
                "incomplete",
                "failures count",
            ),
            (
                "inconsistent errors",
                f'<testsuite tests="1" errors="1">{passing}</testsuite>',
                0,
                "incomplete",
                "errors count",
            ),
            (
                "inconsistent skips",
                f'<testsuite tests="1" skipped="1">{passing}</testsuite>',
                0,
                "incomplete",
                "skipped count",
            ),
            (
                "invalid count",
                f'<testsuite tests="NaN">{passing}</testsuite>',
                0,
                "incomplete",
                "validated",
            ),
            (
                "missing count",
                f"<testsuite>{passing}</testsuite>",
                0,
                "incomplete",
                "missing its tests count",
            ),
            ("missing cases", '<testsuite tests="1"/>', 0, "incomplete", "tests count"),
            (
                "uncontained case",
                f'<testsuites>{passing}<testsuite tests="0"/></testsuites>',
                0,
                "incomplete",
                "belong directly",
            ),
            (
                "conflicting outcomes",
                '<testsuite tests="1"><testcase><failure/><skipped/></testcase></testsuite>',
                0,
                "incomplete",
                "conflicting",
            ),
            ("malformed XML", "<testsuite", 0, "incomplete", "validated"),
            (
                "failure despite zero exit",
                f'<testsuite tests="1" failures="1">{failure}</testsuite>',
                0,
                "failed_tests",
                "test failures",
            ),
            (
                "test failure",
                f'<testsuite tests="1" failures="1">{failure}</testsuite>',
                1,
                "failed_tests",
                "test failures",
            ),
            (
                "test error",
                f'<testsuite tests="1" errors="1">{error}</testsuite>',
                0,
                "incomplete",
                "test errors",
            ),
            (
                "failure marker without summary",
                f'<testsuite tests="1">{failure}</testsuite>',
                0,
                "failed_tests",
                "test failures",
            ),
            (
                "error marker without summary",
                f'<testsuite tests="1">{error}</testsuite>',
                0,
                "incomplete",
                "test errors",
            ),
            (
                "failed runner clean cases",
                f'<testsuite tests="1">{passing}</testsuite>',
                1,
                "incomplete",
                "without JUnit test failures",
            ),
            (
                "passing",
                f'<testsuite tests="1" failures="0" errors="0">{passing}</testsuite>',
                0,
                "passed",
                None,
            ),
            (
                "mixed executed and skipped",
                f'<testsuite tests="2" skipped="1">{passing}{skipped}</testsuite>',
                0,
                "passed",
                None,
            ),
            (
                "nested aggregate",
                f'<testsuites tests="2" skipped="1"><testsuite tests="2" skipped="1"><testsuite tests="1">{passing}</testsuite><testsuite tests="1" skipped="1">{skipped}</testsuite></testsuite></testsuites>',
                0,
                "passed",
                None,
            ),
            (
                "invalid aggregate",
                f'<testsuites tests="2"><testsuite tests="1">{passing}</testsuite></testsuites>',
                0,
                "incomplete",
                "tests count",
            ),
        ):
            with self.subTest(label=label):
                exit_code, run = self.run_experiment(report, runner_exit)
                self.assertEqual(run["status"], expected_status)
                self.assertEqual(exit_code, int(expected_status != "passed"))
                if reason is None:
                    self.assertIsNone(run["reason"])
                else:
                    self.assertIn(reason, run["reason"])
