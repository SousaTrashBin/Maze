"""Fatal extraction preserves evidence without accepting checks over empty facts."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from orchestrator.core.analysis.checks import required_check_ids
from orchestrator.core.application import ContractDocument
from orchestrator.core.results import AnalysisStatus, LogicalScope
from orchestrator.core.tooling.errors import ScanError
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.ingestion import _BaselineFacts, build_application_model
from orchestrator.pipeline.models import Pillar, PillarStatus
from orchestrator.pipeline.policy import DecisionPolicy
from tests.support.models import application_model


class ExtractionFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_fatal_failure_preserves_reason_capture_baseline_and_exact_checks(self):
        for binary in (False, True):
            with self.subTest(binary=binary), tempfile.TemporaryDirectory() as temporary:
                candidate, baseline = Path(temporary) / "candidate", Path(temporary) / "baseline"
                candidate.mkdir()
                baseline.mkdir()
                (candidate / "Client.java").write_text("class Client {}")
                (baseline / "openapi.json").write_text("{}")
                if binary:
                    (candidate / "unknown.asset").write_bytes(b"private-secret\0")
                failure = (
                    "Semgrep skipped input files exceeding its size limit; analysis is incomplete."
                )
                baseline_contracts = (
                    ContractDocument.from_schema("provider", {"openapi": "3.0.0"}),
                )
                with (
                    patch(
                        "orchestrator.pipeline.ingestion._extract_facts",
                        new=AsyncMock(side_effect=ScanError(failure)),
                    ),
                    patch(
                        "orchestrator.pipeline.ingestion._extract_baseline",
                        new=AsyncMock(return_value=_BaselineFacts(contracts=baseline_contracts)),
                    ),
                ):
                    model = await build_application_model(candidate, baseline)
                self.assertEqual(model.baseline_contracts, baseline_contracts)
                self.assertEqual(
                    model.extraction_failure, "Extraction failed (ScanError): " + failure
                )
                self.assertIn("Client.java", model.source_files)
                self.assertTrue(model.source_fingerprint)
                self.assertTrue(model.rule_fingerprint)
                self.assertTrue(model.baseline_fingerprint)
                self.assertTrue(model.baseline_present)
                self.assertEqual(len(model.coverage), int(binary))
                self.assertEqual(len(model.ingestion_failures), 1 + int(binary))
                self.assertNotIn("unusable text", model.extraction_failure)
                for supporting, scope in (
                    (False, LogicalScope.MICROSERVICE_CORE),
                    (True, LogicalScope.CORE_AND_SUPPORTING_CHECKS),
                ):
                    with patch(
                        "orchestrator.core.analysis.runner._run_validator",
                        side_effect=AssertionError("Fatal extraction must not run validators"),
                    ):
                        logical = await analyze(
                            model, Pillar.LOGICAL, include_supporting_checks=supporting
                        )
                    self.assertIs(logical.status, PillarStatus.INCOMPLETE)
                    self.assertEqual(
                        {r.check_id for r in logical.analysis.results}, required_check_ids(scope)
                    )
                    self.assertTrue(
                        all(r.status is AnalysisStatus.INCOMPLETE for r in logical.analysis.results)
                    )
                    self.assertTrue(
                        all(
                            r.failure_reason == model.extraction_failure
                            for r in logical.analysis.results
                        )
                    )
                    self.assertTrue(
                        all(r.coverage == model.coverage for r in logical.analysis.results)
                    )
                    reports = (
                        logical,
                        *[await analyze(model, p) for p in (Pillar.SECURITY, Pillar.ENERGY)],
                    )
                    self.assertTrue(
                        DecisionPolicy(expected_settings=logical.analysis_settings)
                        .evaluate(reports)
                        .operational_failure
                    )

    async def test_unknown_failure_is_sanitized_and_cancellation_propagates(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "Client.java").write_text("class Client {}")
            with patch(
                "orchestrator.pipeline.ingestion._extract_facts",
                new=AsyncMock(side_effect=ValueError("password=private-secret")),
            ):
                model = await build_application_model(root)
            self.assertEqual(model.extraction_failure, "Extraction failed (ValueError).")
            with patch(
                "orchestrator.pipeline.ingestion._extract_facts",
                new=AsyncMock(side_effect=asyncio.CancelledError),
            ):
                with self.assertRaises(asyncio.CancelledError):
                    await build_application_model(root)

    async def test_nonfatal_provider_failure_keeps_other_facts_and_checks(self):
        model = application_model(
            provider_failure="Provider unavailable", ingestion_failures=("Provider unavailable",)
        )
        report = await analyze(model, Pillar.LOGICAL)
        self.assertIs(report.status, PillarStatus.INCOMPLETE)
        self.assertTrue(any(row.status is AnalysisStatus.PASSED for row in report.analysis.results))
        self.assertTrue(
            any(row.status is AnalysisStatus.INCOMPLETE for row in report.analysis.results)
        )
