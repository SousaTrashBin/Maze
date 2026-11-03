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
