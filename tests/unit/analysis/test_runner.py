"""Fast checks of domain behavior; no Semgrep process is launched here."""

import asyncio
import unittest

from orchestrator.core.analysis.runner import run_validators
from orchestrator.core.results import (
    AnalysisStatus,
    ValidationResult,
)
from tests.support.models import application_model
from tests.support.validators import StubValidator


class RunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_runner_reports_failures_but_preserves_cancellation(self) -> None:
        success = ValidationResult(validator_name="Healthy")
        report = await run_validators(
            (StubValidator(ValueError("failed")), StubValidator(success)), application_model()
        )
        self.assertIs(report.results[0].status, AnalysisStatus.INCOMPLETE)
        self.assertIn("ValueError: failed", report.results[0].failure_reason)
        self.assertIs(report.results[1], success)
        self.assertEqual(report.exit_code, 1)
        with self.assertRaises(asyncio.CancelledError):
            await run_validators((StubValidator(asyncio.CancelledError()),), application_model())
