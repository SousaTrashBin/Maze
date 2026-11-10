"""Typed CI policy and unified reports retain all findings in every view."""

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from orchestrator.core.analysis.checks import required_check_ids
from orchestrator.core.analysis.settings import LogicalAnalysisSettings
from orchestrator.core.results import Severity, Violation
from orchestrator.pipeline.cli import failed_reports, parser
from orchestrator.pipeline.models import Pillar, PillarStatus
from orchestrator.pipeline.policy import DecisionPolicy
from orchestrator.pipeline.reporting import write_report
from orchestrator.reporting.grouping import ReportView
from tests.support.reports import reports


class DecisionTests(unittest.TestCase):
    def test_findings_and_incomplete_analysis_have_distinct_outcomes(self):
        warning = Violation(
            severity=Severity.WARNING,
            file="Client.java",
            line_number=1,
            line_content="call()",
            issue="Review this dependency",
        )
        policy = DecisionPolicy()
        self.assertTrue(policy.evaluate(reports(finding=warning)).allowed)
        failed = policy.evaluate(reports(finding=replace(warning, severity=Severity.ERROR)))
        self.assertFalse(failed.allowed)
        self.assertFalse(failed.operational_failure)
        incomplete = policy.evaluate(reports(failure="Scanner failed"))
        self.assertFalse(incomplete.allowed)
        self.assertTrue(incomplete.operational_failure)
        self.assertNotIn(Pillar.LOGICAL, incomplete.coverage)

    def test_missing_duplicate_mixed_and_inconsistent_reports_fail_closed(self):
        original = reports()
        cases = (
            original[:-1],
            (original[0], original[0], original[2]),
            (replace(original[0], source_fingerprint="other"), *original[1:]),
            (replace(original[0], status=PillarStatus.FAILED), *original[1:]),
            (original[0], replace(original[1], status=PillarStatus.PASSED), original[2]),
            (original[0], replace(original[1], analysis=original[0].analysis), original[2]),
        )
        for case in cases:
            with self.subTest(case=case):
                decision = DecisionPolicy().evaluate(case)
                self.assertFalse(decision.allowed)
                self.assertTrue(decision.operational_failure)

    def test_exact_check_inventory_and_settings_are_required(self):
        original = reports()
        logical = original[0]
        for results in (logical.analysis.results[:-1], logical.analysis.results * 2):
            altered = replace(logical, analysis=replace(logical.analysis, results=results))
            self.assertTrue(DecisionPolicy().evaluate((altered, *original[1:])).operational_failure)
        settings = LogicalAnalysisSettings(chain_length=7, hub_degree=9)
        self.assertFalse(DecisionPolicy().evaluate(reports(settings=settings)).allowed)
        self.assertTrue(
            DecisionPolicy(expected_settings=settings).evaluate(reports(settings=settings)).allowed
        )

    def test_skips_remain_visible_and_strict_coverage_blocks_them(self):
        partial = reports(skip="No baseline was supplied.")
        self.assertTrue(DecisionPolicy().evaluate(partial).allowed)
        self.assertFalse(DecisionPolicy(require_complete_coverage=True).evaluate(partial).allowed)
        for pillar in partial[1:]:
            self.assertEqual(pillar.status, PillarStatus.NOT_IMPLEMENTED)
            self.assertIsNone(pillar.to_dict()["metrics"])

    def test_ingestion_failure_produces_exact_inventory_and_three_honest_reports(self):
        settings = LogicalAnalysisSettings()
        result = failed_reports("Capture failed.", settings)
        decision = DecisionPolicy().evaluate(result)
        self.assertEqual(len(result), 3)
        self.assertTrue(decision.operational_failure)
        self.assertEqual(
            {row.check_id for row in result[0].analysis.results},
            required_check_ids(settings.scope),
        )
        self.assertTrue(all(row.failure_reason for row in result[0].analysis.results))


class UnifiedReportTests(unittest.TestCase):
    def test_views_change_only_presentation_and_write_exactly_three_artifacts(self):
        finding = Violation(
            severity=Severity.ERROR,
            file="orders/Client.java",
            line_number=3,
            line_content="call()",
            issue="Contract mismatch",
            rule_id="maze:example",
            tool_message="Original analyzer detail",
        )
        original = reports(finding=finding)
        decision = DecisionPolicy().evaluate(original)
        saved = []
        with tempfile.TemporaryDirectory() as temporary:
            for view in ReportView:
                directory = Path(temporary) / view.value
                write_report(
                    original,
                    decision,
                    directory,
                    target_name="<application>",
                    view=view,
                    tool_versions={"semgrep": "locked"},
                )
                self.assertEqual(
                    {path.name for path in directory.iterdir()},
                    {"report.json", "report.txt", "summary.md"},
                )
                payload = json.loads((directory / "report.json").read_text())
                saved.append(payload)
                self.assertEqual(len(payload["reports"]), 3)
                security = next(row for row in payload["reports"] if row["pillar"] == "security")
                self.assertEqual(security["status"], "NOT_IMPLEMENTED")
                self.assertEqual(security["results"], [])
                self.assertTrue(security["reason"])
                for field in (
                    "errors",
                    "warnings",
                    "metrics",
                    "analysis_settings",
                    "logical_scope",
                ):
                    self.assertIsNone(security[field])
                self.assertRegex(
                    (directory / "report.txt").read_text(), r"security\s+NOT_IMPLEMENTED"
                )
                self.assertIn(
                    "| security | NOT_IMPLEMENTED |", (directory / "summary.md").read_text()
                )
                self.assertTrue(payload["analysis_complete"])
                self.assertFalse(payload["decision"]["allowed"])
                self.assertIn("NOT_IMPLEMENTED", (directory / "summary.md").read_text())
                self.assertIn("Contract mismatch", (directory / "report.txt").read_text())
        self.assertEqual(saved[0], saved[1])
        self.assertEqual(saved[1], saved[2])

    def test_public_command_has_one_flow_with_enforcement_by_default(self):
        args = parser().parse_args(["run", "--target", "/source", "--output", "/reports"])
        self.assertEqual(args.policy_mode, "enforce")
        self.assertEqual(args.view, ReportView.OVERVIEW)
        self.assertFalse(hasattr(args, "include_supporting_checks"))


class EnergyPlaceholderTests(unittest.IsolatedAsyncioTestCase):
    async def test_energy_uses_unavailable_dispatch_and_never_claims_success(self):
        from contextlib import ExitStack
        from unittest.mock import AsyncMock, call, patch

        from orchestrator.pipeline.analysis import _unavailable_report, analyze
        from tests.support.models import application_model

        original = reports()
        model = application_model(
            source_fingerprint=original[0].source_fingerprint,
            rule_fingerprint=original[0].rule_fingerprint,
            source_revision=original[0].source_revision,
        )
        with ExitStack() as stack:
            dispatch = stack.enter_context(
                patch(
                    "orchestrator.pipeline.analysis._unavailable_report", wraps=_unavailable_report
                )
            )
            runner = stack.enter_context(
                patch(
                    "orchestrator.pipeline.analysis.run_validators",
                    new=AsyncMock(
                        side_effect=AssertionError("Unavailable pillars must not run checks")
                    ),
                )
            )
            for operation in (
                "open",
                "read_text",
                "read_bytes",
                "exists",
                "is_file",
                "is_dir",
                "rglob",
            ):
                stack.enter_context(
                    patch.object(
                        Path,
                        operation,
                        side_effect=AssertionError("Unavailable pillars must not access files"),
                    )
                )
            energy = await analyze(model, Pillar.ENERGY)
            security = await analyze(model, Pillar.SECURITY)
        self.assertEqual(
            dispatch.call_args_list, [call(model, Pillar.ENERGY), call(model, Pillar.SECURITY)]
        )
        runner.assert_not_called()
        self.assertIsNot(energy, security)
        self.assertIs(energy.pillar, Pillar.ENERGY)
        self.assertIs(security.pillar, Pillar.SECURITY)
        self.assertIs(energy.status, PillarStatus.NOT_IMPLEMENTED)
        self.assertIsNone(energy.analysis)
        self.assertFalse(energy.coverage_complete)
        self.assertEqual(
            energy.reason, "No static analyzer implemented; no score or estimate produced."
        )
        self.assertEqual(
            (energy.source_fingerprint, energy.rule_fingerprint, energy.source_revision),
            (model.source_fingerprint, model.rule_fingerprint, model.source_revision),
        )
        payload = energy.to_dict()
        self.assertEqual(payload["results"], [])
        for field in ("metrics", "errors", "warnings", "analysis_settings", "logical_scope"):
            self.assertIsNone(payload[field])
        actual = (original[0], security, energy)
        decision = DecisionPolicy().evaluate(actual)
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.coverage, (Pillar.LOGICAL,))
        for status in (PillarStatus.PASSED, PillarStatus.FAILED, PillarStatus.INCOMPLETE):
            with self.subTest(status=status):
                rejected = DecisionPolicy().evaluate((*actual[:2], replace(energy, status=status)))
                self.assertFalse(rejected.allowed)
                self.assertTrue(rejected.operational_failure)
        rejected = DecisionPolicy().evaluate(
            (*actual[:2], replace(energy, analysis=original[0].analysis))
        )
        self.assertFalse(rejected.allowed)
        self.assertTrue(rejected.operational_failure)
