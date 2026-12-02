"""Console run summaries distinguish completion, coverage, gate and enforcement."""

import json
import unittest
from dataclasses import asdict, replace
from io import BytesIO, StringIO, TextIOWrapper
from pathlib import Path
from tempfile import TemporaryDirectory

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import AnalysisReport, Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.pipeline.models import GateDecision, Pillar, PillarReport, PillarStatus
from orchestrator.pipeline.reporting import render_run, write_report
from orchestrator.reporting.grouping import ReportView
from orchestrator.reporting.terminal import TextReporter


class RunSummaryTests(unittest.TestCase):
    def test_run_header_counts_groups_for_selected_view(self):
        violations = tuple(
            Violation(
                severity=Severity.WARNING,
                file="Topology Graph",
                line_number=0,
                line_content=" -> ".join(path),
                issue="Structural dependency candidate",
                rule_id=RuleId.CHAIN,
                presentation=FindingPresentation(
                    identity=path,
                    title="Dependency path",
                    category="dependency path",
                    entities=(ReportEntity("Dependency path", " → ".join(path)),),
                ),
            )
            for path in (
                ("orders", "billing", "inventory", "shipping"),
                ("orders", "billing", "inventory", "stock"),
            )
        )
        analysis = AnalysisReport(
            (
                ValidationResult(
                    validator_name="Chains",
                    check_id=LogicalCheckId.MESSAGE_CHAINS,
                    violations=violations,
                ),
            )
        )
        reports = (
            PillarReport(Pillar.LOGICAL, PillarStatus.PASSED, "source", "rules", analysis=analysis),
        )
        for view, expected in (
            (ReportView.OVERVIEW, "1 issue group · 2 findings"),
            (ReportView.DETAILED, "2 issue groups · 2 findings"),
            (ReportView.DEBUG, "2 issue groups · 2 findings"),
        ):
            output = StringIO()
            render_run(
                reports,
                GateDecision(True, (Pillar.LOGICAL,), ()),
                reporter=TextReporter(view=view),
                stream=output,
                policy_mode="enforce",
                output=Path("/tmp/reports"),
                target_name="fixture",
            )
            self.assertIn(expected, output.getvalue())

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
        self.assertRegex(text, r"Security\s+Unavailable")
        self.assertEqual(text.count("Generation unavailable"), 1)
        self.assertLess(text.index("Generation unavailable"), text.index("Basis"))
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

    def test_terminal_and_json_share_typed_completion_without_completing_unavailable_pillars(self):
        clean = AnalysisReport((ValidationResult(validator_name="REST"),))
        error = AnalysisReport(
            (
                ValidationResult(
                    validator_name="REST",
                    violations=(
                        Violation(
                            severity=Severity.ERROR,
                            file="Client.java",
                            line_number=1,
                            line_content="call()",
                            issue="Mismatch",
                        ),
                    ),
                ),
            )
        )
        partial = AnalysisReport(
            (ValidationResult(validator_name="Evolution", skipped_reason="No baseline"),)
        )
        logical = PillarReport(
            Pillar.LOGICAL, PillarStatus.PASSED, "source", "rules", analysis=clean
        )
        placeholders = tuple(
            PillarReport(
                p,
                PillarStatus.NOT_IMPLEMENTED,
                "source",
                "rules",
                reason="No analyzer implemented.",
            )
            for p in (Pillar.SECURITY, Pillar.ENERGY)
        )
        cases = (
            ("available", logical, placeholders, False, True),
            (
                "findings",
                replace(logical, status=PillarStatus.FAILED, analysis=error),
                placeholders,
                False,
                True,
            ),
            ("partial", replace(logical, analysis=partial), placeholders, False, True),
            (
                "unavailable",
                replace(logical, status=PillarStatus.NOT_IMPLEMENTED, analysis=None),
                placeholders,
                False,
                False,
            ),
            ("missing-data", replace(logical, analysis=None), placeholders, False, False),
            ("operational", logical, placeholders, True, False),
            (
                "incomplete-peer",
                logical,
                (replace(placeholders[0], status=PillarStatus.INCOMPLETE), placeholders[1]),
                False,
                False,
            ),
        )
        with TemporaryDirectory() as temporary:
            for name, current, peers, operational, complete in cases:
                with self.subTest(case=name):
                    typed = (current, *peers)
                    decision = GateDecision(False, (), ("Diagnostic outcome",), operational)
                    before = [report.to_dict() for report in typed]
                    saved = []
                    for view in ReportView:
                        directory = Path(temporary) / name / view.value
                        write_report(typed, decision, directory, target_name=name, view=view)
                        payload = json.loads((directory / "report.json").read_text())
                        saved.append(payload)
                        self.assertEqual(payload["analysis_complete"], complete)
                        self.assertEqual(payload["coverage_complete"], current.coverage_complete)
                        self.assertEqual(payload["reports"], before)
                        self.assertEqual(payload["decision"], decision.to_dict())
                        self.assertEqual(
                            set(payload),
                            {
                                "schema_version",
                                "target",
                                "analysis_complete",
                                "coverage_complete",
                                "policy_mode",
                                "tool_versions",
                                "decision",
                                "reports",
                            },
                        )
                        text = (directory / "report.txt").read_text()
                        self.assertIn(
                            "Run         " + ("Completed" if complete else "Incomplete"), text
                        )
                        self.assertTrue((directory / "summary.md").read_text())
                        markdown = (directory / "summary.md").read_text()
                        self.assertEqual(markdown.count("Run: **"), 1)
                        self.assertIn(
                            f"Run: **{'Completed' if complete else 'Incomplete'}**", markdown
                        )
                        self.assertIn("Coverage: **Partial**", markdown)
                        security_status = (
                            "Incomplete" if name == "incomplete-peer" else "Unavailable"
                        )
                        self.assertIn(f"| Security | {security_status} |", markdown)
                        self.assertIn("| Energy | Unavailable |", markdown)
                        for report in payload["reports"][1:]:
                            self.assertIsNone(report["metrics"])
                            self.assertEqual(report["results"], [])
                    self.assertTrue(all(payload == saved[0] for payload in saved))
                    self.assertEqual([report.to_dict() for report in typed], before)
