"""CLI failure publication and enforcement are independent of analyzer details."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from orchestrator.core.results import Severity, Violation
from orchestrator.pipeline.cli import execute, parser
from tests.support.models import application_model
from tests.support.reports import reports


class RunTests(unittest.IsolatedAsyncioTestCase):
    async def test_report_mode_suppresses_findings_but_never_operational_failure(self):
        model = application_model(target_name="fixture")
        finding = Violation(
            severity=Severity.ERROR,
            file="Client.java",
            line_number=1,
            line_content="call()",
            issue="Mismatch",
        )
        for mode, failure, expected in (
            ("enforce", None, 1),
            ("report", None, 0),
            ("report", "Scanner failed", 1),
        ):
            with (
                self.subTest(mode=mode, failure=failure),
                tempfile.TemporaryDirectory() as temporary,
            ):
                directory = Path(temporary)
                target = directory / "source"
                target.mkdir()
                result = reports(failure=failure, finding=None if failure else finding)
                args = parser().parse_args(
                    [
                        "run",
                        "--target",
                        str(target),
                        "--output",
                        str(directory / "reports"),
                        "--policy-mode",
                        mode,
                        "--no-color",
                    ]
                )
                with (
                    patch(
                        "orchestrator.pipeline.ingestion.build_application_model",
                        new=AsyncMock(return_value=model),
                    ),
                    patch("orchestrator.pipeline.cli.analyze", new=AsyncMock(side_effect=result)),
                ):
                    self.assertEqual(await execute(args), expected)
                saved = json.loads((directory / "reports/report.json").read_text())
                self.assertFalse(saved["decision"]["allowed"])
                self.assertEqual(saved["analysis_complete"], failure is None)

    async def test_ingestion_failure_publishes_safe_diagnostics_in_report_mode(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            args = parser().parse_args(
                [
                    "run",
                    "--target",
                    str(root / "missing"),
                    "--output",
                    str(root / "reports"),
                    "--policy-mode",
                    "report",
                ]
            )
            with patch(
                "orchestrator.pipeline.ingestion.build_application_model",
                new=AsyncMock(side_effect=ValueError("password=secret-input-value")),
            ):
                self.assertEqual(await execute(args), 1)
            saved = (root / "reports/report.json").read_text()
            self.assertNotIn("secret-input-value", saved)
            self.assertIn("ValueError", saved)
            self.assertEqual(len(json.loads(saved)["reports"]), 3)

    async def test_reports_cannot_modify_candidate_or_baseline(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for option in ("--target", "--baseline"):
                target, baseline = root / "candidate", root / "baseline"
                selected = target if option == "--target" else baseline
                args = parser().parse_args(
                    [
                        "run",
                        "--target",
                        str(target),
                        "--baseline",
                        str(baseline),
                        "--output",
                        str(selected / "reports"),
                    ]
                )
                with self.assertRaisesRegex(ValueError, "outside"):
                    await execute(args)

    async def test_cancellation_publishes_incomplete_reports_and_propagates(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            args = parser().parse_args(
                [
                    "run",
                    "--target",
                    str(root / "source"),
                    "--output",
                    str(root / "reports"),
                ]
            )
            with (
                patch(
                    "orchestrator.pipeline.ingestion.build_application_model",
                    new=AsyncMock(side_effect=asyncio.CancelledError),
                ),
                self.assertRaises(asyncio.CancelledError),
            ):
                await execute(args)
            payload = json.loads((root / "reports/report.json").read_text())
            self.assertFalse(payload["analysis_complete"])
            self.assertTrue(payload["decision"]["operational_failure"])

    async def test_existing_results_are_rejected_before_capture_and_preserved(self):
        for filename in ("report.json", "report.txt", "summary.md"):
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                output = root / "reports"
                output.mkdir()
                if filename == "summary.md":
                    external = root / "source.txt"
                    external.write_text("previous invocation")
                    (output / filename).symlink_to(external)
                else:
                    (output / filename).write_text("previous invocation")
                args = parser().parse_args(
                    ["run", "--target", str(root / "source"), "--output", str(output)]
                )
                with (
                    patch(
                        "orchestrator.pipeline.ingestion.build_application_model",
                        new=AsyncMock(return_value=application_model()),
                    ) as capture,
                    patch(
                        "orchestrator.pipeline.cli.analyze", new=AsyncMock(side_effect=reports())
                    ),
                    patch(
                        "orchestrator.pipeline.cli.write_report",
                        side_effect=RuntimeError("Injected publication failure"),
                    ),
                ):
                    with self.assertRaises(FileExistsError):
                        await execute(args)
                capture.assert_not_awaited()
                self.assertEqual((output / filename).read_text(), "previous invocation")

    async def test_initial_action_summary_is_allowed_and_replaced(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "reports"
            output.mkdir()
            (output / "summary.md").write_text("# MAZE analysis did not finish\n")
            args = parser().parse_args(
                ["run", "--target", str(root / "source"), "--output", str(output)]
            )
            with (
                patch(
                    "orchestrator.pipeline.ingestion.build_application_model",
                    new=AsyncMock(return_value=application_model()),
                ),
                patch("orchestrator.pipeline.cli.analyze", new=AsyncMock(side_effect=reports())),
            ):
                self.assertEqual(await execute(args), 0)
            self.assertEqual(
                {p.name for p in output.iterdir()}, {"report.json", "report.txt", "summary.md"}
            )
            self.assertNotIn("did not finish", (output / "summary.md").read_text())
            self.assertEqual([p.name for p in root.iterdir()], ["reports"])

    async def test_publication_and_console_failures_fail_report_mode_without_accepting_json(self):
        for function in ("write_report", "render_run"):
            with self.subTest(function=function), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                output = root / "reports"
                args = parser().parse_args(
                    [
                        "run",
                        "--target",
                        str(root / "source"),
                        "--output",
                        str(output),
                        "--policy-mode",
                        "report",
                    ]
                )
                with (
                    patch(
                        "orchestrator.pipeline.ingestion.build_application_model",
                        new=AsyncMock(return_value=application_model()),
                    ),
                    patch(
                        "orchestrator.pipeline.cli.analyze", new=AsyncMock(side_effect=reports())
                    ),
                    patch(
                        "orchestrator.pipeline.cli." + function,
                        side_effect=RuntimeError("password=secret-publication-value"),
                    ),
                ):
                    self.assertEqual(await execute(args), 1)
                self.assertFalse((output / "report.json").exists())
                summary = (output / "summary.md").read_text()
                self.assertIn("incomplete", summary.lower())
                self.assertIn("RuntimeError", summary)
                self.assertNotIn("secret-publication-value", summary)

    async def test_cancellation_survives_failure_to_publish_its_diagnostics(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "reports"
            args = parser().parse_args(
                ["run", "--target", str(root / "source"), "--output", str(output)]
            )
            with (
                patch(
                    "orchestrator.pipeline.ingestion.build_application_model",
                    new=AsyncMock(side_effect=asyncio.CancelledError),
                ),
                patch(
                    "orchestrator.pipeline.cli.write_report",
                    side_effect=OSError("private write detail"),
                ),
            ):
                with self.assertRaises(asyncio.CancelledError):
                    await execute(args)
            self.assertFalse((output / "report.json").exists())
            self.assertIn("OSError", (output / "summary.md").read_text())
