"""Console run summaries distinguish completion, coverage, gate and enforcement."""

import unittest
from dataclasses import asdict
from io import BytesIO, StringIO, TextIOWrapper
from pathlib import Path

from orchestrator.core.results import AnalysisReport, ValidationResult
from orchestrator.pipeline.models import GateDecision, Pillar, PillarReport, PillarStatus
from orchestrator.pipeline.reporting import render_run
from orchestrator.reporting.terminal import TextReporter


class RunSummaryTests(unittest.TestCase):
    def test_unavailable_pillars_keep_overall_coverage_partial_and_headings_safe(self):
        analysis = AnalysisReport((ValidationResult(validator_name="REST"),))
        reports = [
            PillarReport(
                p,
                PillarStatus.PASSED if p is Pillar.LOGICAL else PillarStatus.NOT_IMPLEMENTED,
                "source",
                "rules",
                analysis=analysis if p is Pillar.LOGICAL else None,
            )
            for p in Pillar
        ]
        buffer = BytesIO()
        stream = TextIOWrapper(buffer, encoding="ascii")
        render_run(
            reports,
            GateDecision(True, (Pillar.LOGICAL,), ()),
            reporter=TextReporter(),
            stream=stream,
            policy_mode="report",
            output=Path("/tmp/reports"),
            target_name="evil\x1b]2;PWN\x07",
        )
        stream.flush()
        text = buffer.getvalue().decode("ascii")
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x07", text)
        self.assertIn("Coverage    Partial", text)
        self.assertIn("Logical coverage", text)

    def test_reporting_mode_retains_blocked_gate_and_unavailable_pillars(self):
        analysis = AnalysisReport(
            (
                ValidationResult(
                    validator_name="REST",
                    check_id="contract.rest_compatibility",
                    failure_reason="Generation unavailable",
                ),
            )
        )
        reports = [
            PillarReport(
                p,
                PillarStatus.INCOMPLETE if p is Pillar.LOGICAL else PillarStatus.NOT_IMPLEMENTED,
                "source",
                "rules",
                analysis=analysis if p is Pillar.LOGICAL else None,
            )
            for p in Pillar
        ]
        before = tuple(asdict(report) for report in reports)
        output = StringIO()
        render_run(
            reports,
            GateDecision(False, (), ("Logical incomplete",)),
            reporter=TextReporter(),
            stream=output,
            policy_mode="report",
            output=Path("/tmp/reports"),
            target_name="project",
        )
        text = output.getvalue()
        self.assertIn("Incomplete", text)
        self.assertIn("0 findings (0 errors, 0 warnings, 0 informational)", text)
        self.assertIn("Blocked", text)
        self.assertIn("Off", text)
        self.assertIn("report mode", text)
        self.assertIn("NOT_IMPLEMENTED", text)
        self.assertIn("/tmp/reports", text)
        self.assertNotIn("# Unified", text)
        self.assertNotIn("**", text)
        self.assertEqual(tuple(asdict(report) for report in reports), before)

    def test_completed_partial_run_does_not_claim_full_coverage(self):
        analysis = AnalysisReport(
            (ValidationResult(validator_name="Evolution", skipped_reason="No baseline"),)
        )
        report = PillarReport(
            Pillar.LOGICAL, PillarStatus.PASSED, "source", "rules", analysis=analysis
        )
        output = StringIO()
        render_run(
            [report],
            GateDecision(True, (Pillar.LOGICAL,), ()),
            reporter=TextReporter(),
            stream=output,
            policy_mode="enforce",
            output=Path("/tmp/reports"),
            target_name="project",
        )
        text = output.getvalue()
        self.assertIn("Completed", text)
        self.assertIn("Partial", text)
        self.assertIn("Allowed", text)
        self.assertIn("On", text)
        self.assertNotIn("Reported outcome: PASSED", text)
