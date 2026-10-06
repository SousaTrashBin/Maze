"""Fast checks of domain behavior; no Semgrep process is launched here."""

import asyncio
import json
import unittest
from pathlib import Path

from orchestrator.core.base_validator import BaseValidator, TargetPath
from orchestrator.core.models import (
    AnalysisReport,
    AnalysisStatus,
    Severity,
    ValidationResult,
    Violation,
)
from orchestrator.core.runner import run_validators
from orchestrator.logical_analysis.graph_analysis.base_graph import ServiceResolver
from orchestrator.logical_analysis.infra_analysis.shared_persistency import (
    SharedPersistencyValidator,
)


class ResultTests(unittest.TestCase):
    def test_report_aggregates_findings_failures_and_skips(self) -> None:
        finding = Violation(
            severity=Severity.ERROR,
            file="Orders.java",
            line_number=3,
            line_content="source",
            issue="Invalid contract",
        )
        result = ValidationResult(validator_name="Contract", violations=(finding,))
        report = AnalysisReport(
            (
                result,
                ValidationResult(validator_name="Scanner", failure_reason="tool failed"),
                ValidationResult(validator_name="Diff", skipped_reason="no baseline"),
            )
        )
        self.assertIs(result.status, AnalysisStatus.FAILED)
        self.assertEqual(result.violations_count, 1)
        self.assertIs(report.results[1].status, AnalysisStatus.INCOMPLETE)
        self.assertIs(report.results[2].status, AnalysisStatus.SKIPPED)
        self.assertEqual(report.error_count, 2)
        self.assertEqual(report.exit_code, 1)
        self.assertEqual(
            json.loads(json.dumps(result.to_dict()))["violations"][0]["severity"], "ERROR"
        )
        with self.assertRaises(ValueError):
            ValidationResult(
                validator_name="Impossible", skipped_reason="skip", violations=(finding,)
            )

    def test_database_identity_preserves_ports_and_excludes_credentials(self) -> None:
        normalize = SharedPersistencyValidator.normalize_database
        expected = normalize("postgres://db/orders")
        self.assertEqual(normalize("jdbc:postgresql://user:secret@DB:5432/orders"), expected)
        self.assertNotEqual(normalize("postgres://db:5433/orders"), expected)
        self.assertNotEqual(normalize("mysql://db/orders"), expected)
        self.assertNotIn("secret", normalize("mongodb://user:secret@db/orders"))
        self.assertIsNone(normalize("unknown://user:secret@db/orders"))

    def test_service_resolution_requires_an_unambiguous_local_target(self) -> None:
        resolver = ServiceResolver(
            {
                "orders": {
                    "payments.url": "http://payment-api:8080",
                    "spring.application.name": "duplicate",
                },
                "payments": {"spring.application.name": "payment-api"},
                "inventory": {"spring.application.name": "duplicate"},
            }
        )
        self.assertEqual(resolver.resolve("orders", "${payments.url}"), "payments")
        self.assertIsNone(resolver.resolve("orders", "https://api.example.com"))
        self.assertIsNone(resolver.resolve("orders", "duplicate"))
        self.assertIsNone(resolver.resolve("orders", "${undefined}"))
        collision = ServiceResolver(
            {"orders": {}, "payments": {}}, blocked_aliases=frozenset({"payments-service"})
        )
        self.assertIsNone(collision.resolve("orders", "http://payments"))


class StubValidator(BaseValidator):
    def __init__(self, outcome: ValidationResult | BaseException) -> None:
        self.outcome = outcome

    @property
    def name(self) -> str:
        return "Stub"

    @property
    def description(self) -> str:
        return "Test orchestration without an external process."

    async def validate(self, target_dir: TargetPath) -> ValidationResult:
        await asyncio.sleep(0)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


class RunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_runner_reports_failures_but_preserves_cancellation(self) -> None:
        success = ValidationResult(validator_name="Healthy")
        report = await run_validators(
            (StubValidator(ValueError("failed")), StubValidator(success)), Path(".")
        )
        self.assertIs(report.results[0].status, AnalysisStatus.INCOMPLETE)
        self.assertIn("ValueError: failed", report.results[0].failure_reason)
        self.assertIs(report.results[1], success)
        self.assertEqual(report.exit_code, 1)
        with self.assertRaises(asyncio.CancelledError):
            await run_validators((StubValidator(asyncio.CancelledError()),), Path("."))
