"""Presentation filters must preserve findings, failures and underlying evidence."""

import json
import os
import unittest
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.diagnostics import buf_message
from orchestrator.core.results import AnalysisReport, Severity, ValidationResult, Violation
from orchestrator.pipeline.models import GateDecision, Pillar, PillarReport, PillarStatus
from orchestrator.pipeline.reporting import write_report
from orchestrator.reporting.grouping import ReportView
from orchestrator.reporting.markdown import MarkdownReporter
from orchestrator.reporting.terminal import TextReporter


class ReportingTests(unittest.TestCase):
    def test_missing_generation_inputs_render_incomplete_reports_in_every_view(self):
        report = AnalysisReport(
            (
                ValidationResult(
                    validator_name="REST compatibility",
                    failure_reason="Provider generation selections are missing.",
                    coverage=(
                        CoverageIssue(
                            CoverageReason.MISSING_GENERATION_INPUT,
                            "producer",
                            0,
                            "Select reviewed provider inputs.",
                        ),
                    ),
                ),
            )
        )
        for view in ReportView:
            with self.subTest(view=view):
                output = StringIO()
                TextReporter(view=view).render(report, stream=output)
                markdown = MarkdownReporter().render(report, view)
                self.assertIn("Provider generation selections are missing", output.getvalue())
                self.assertIn("Provider generation selections are missing", markdown)
                self.assertIn("partial", output.getvalue().lower())
                if view is not ReportView.OVERVIEW:
                    self.assertIn(
                        "Reviewed provider generation inputs unavailable", output.getvalue()
                    )
                    self.assertIn("Reviewed provider generation inputs unavailable", markdown)

    def test_saved_reports_share_findings_and_preserve_coverage_evidence(self) -> None:
        analysis = AnalysisReport(
            (
                ValidationResult(
                    validator_name="REST compatibility",
                    violations=(
                        Violation(
                            severity=Severity.ERROR,
                            file="orders/Client.java",
                            line_number=8,
                            line_content='String evidence = "```";',
                            issue="Producer does not declare this route.",
                            rule_id="maze:rest-route-declared",
                        ),
                    ),
                    coverage=(
                        CoverageIssue(
                            CoverageReason.UNKNOWN_SCHEMA,
                            "orders/Client.java",
                            8,
                            "Unknown response shape",
                        ),
                    ),
                ),
            )
        )
        report = PillarReport(Pillar.LOGICAL, PillarStatus.FAILED, "source", "rules", analysis)
        with TemporaryDirectory() as temporary:
            for view in ReportView:
                directory = Path(temporary) / view.value
                write_report(
                    (report,),
                    GateDecision(False, (), ()),
                    directory,
                    target_name="fixture",
                    view=view,
                )
                text = (directory / "report.txt").read_text()
                markdown = (directory / "summary.md").read_text()
                self.assertIn("maze:rest-route-declared", text)
                self.assertIn("orders/Client.java:8", text)
                self.assertIn("Producer does not declare this route.", markdown)
                if view is ReportView.OVERVIEW:
                    self.assertNotIn("````text\n", markdown)
                    self.assertNotIn("Unknown response shape", text)
                else:
                    self.assertIn("````text\n", markdown)
                    self.assertIn("Unknown response shape", text)
                    self.assertIn("Unknown response shape", markdown)
                self.assertEqual(
                    json.loads((directory / "report.json").read_text())["reports"][0],
                    report.to_dict(),
                )

    def test_normal_and_debug_output_preserve_errors_and_evidence(self) -> None:
        result = ValidationResult(
            validator_name="Contract",
            violations=tuple(
                Violation(
                    severity=severity,
                    file="Client.java",
                    line_number=10,
                    line_content="call();\n    next();",
                    issue=f"Finding\n{severity.value}",
                )
                for severity in Severity
            ),
            notes=("Bounded policy",),
            coverage=(
                CoverageIssue(CoverageReason.UNKNOWN_SCHEMA, "Client.java", 10, "Unknown DTO"),
            ),
        )
        report = AnalysisReport(
            (
                result,
                ValidationResult(validator_name="Scanner", failure_reason="Scanner unavailable"),
                ValidationResult(validator_name="Clean"),
                ValidationResult(validator_name="Diff", skipped_reason="No baseline"),
            )
        )
        evidence = result.to_dict()
        normal = StringIO()
        TextReporter(view=ReportView.DETAILED, width=160).render(report, stream=normal)
        output = normal.getvalue()
        self.assertIn("error: [Contract] Finding ERROR\n  ╭─ Client.java:10", output)
        self.assertIn("warning: [Contract] Finding WARNING\n  ╭─ Client.java:10", output)
        self.assertIn("Analyzer failure: Scanner — Scanner unavailable", output)
        self.assertIn("3 findings (1 error, 1 warning, 1 informational)", output)
        self.assertIn("1 analyzer failure", output)
        self.assertIn("Analysis failed", output)
        self.assertIn("  10 │ call();\n  11 │     next();", output)
        for hidden in ("coverage:", "Clean", "\033["):
            self.assertNotIn(hidden, output)

        self.assertIn("info: [Contract] Finding INFO", output)
        self.assertIn("Skipped: Diff", output)
        self.assertIn("Coverage limit:", output)
        debug = StringIO()
        TextReporter(view=ReportView.DEBUG, width=160).render(report, stream=debug)
        for visible in (
            "info:",
            "Reason: UNKNOWN_SCHEMA",
            "Bounded policy",
            "passed  Clean",
            "No baseline",
        ):
            self.assertIn(visible, debug.getvalue())
        self.assertEqual(result.to_dict(), evidence)
        self.assertEqual(report.exit_code, 1)

    def test_color_is_opt_in_for_reporter(self) -> None:
        report = AnalysisReport(
            (ValidationResult(validator_name="Scanner", failure_reason="Failed"),)
        )
        output = StringIO()
        with patch.dict("os.environ"):
            os.environ.pop("NO_COLOR", None)
            TextReporter(use_color=True).render(report, stream=output)
        self.assertIn("\033[", output.getvalue())
        self.assertIn("Incomplete", output.getvalue())

    def test_buf_diagnostics_explain_replica_differences_without_fake_locations(self) -> None:
        messages = (
            (
                "FIELD_NO_DELETE_UNLESS_NUMBER_RESERVED",
                'Previously present field "2" with name "source" on message "Request" was deleted without reserving the number "2".',
            ),
            (
                "FIELD_SAME_NAME",
                'Field "1" on message "Request" changed name from "match_id" to "matchId".',
            ),
        )
        result = ValidationResult(
            validator_name="gRPC",
            violations=tuple(
                Violation(
                    severity=Severity.ERROR,
                    file="history/src/main/proto/training.proto",
                    line_number=0,
                    line_content="app.TrainingService",
                    issue=f"gRPC schema mismatch: {buf_message(message)}",
                    details=(
                        "RPC service: app.TrainingService",
                        "Schema comparison: history against reference analysis",
                        "Replica comparison; client/server roles are unresolved.",
                    ),
                    rule_id=f"maze:buf-{rule.lower().replace(chr(95), chr(45))}",
                    tool_message=message,
                )
                for rule, message in messages
            ),
        )
        evidence = result.to_dict()
        report = AnalysisReport((result,))
        normal = StringIO()
        TextReporter(view=ReportView.DETAILED, width=160).render(report, stream=normal)
        output = normal.getvalue()
        self.assertIn("--> history/src/main/proto/training.proto", output)
        self.assertNotIn("training.proto:0", output)
        self.assertIn("missing field 'source' (#2)", output)
        self.assertIn("names field #1 'matchId'", output)
        self.assertIn("Schema comparison: history against reference analysis", output)
        self.assertIn("RPC service: app.TrainingService", output)
        finding_lines = [line for line in output.splitlines() if " error: [" in line]
        self.assertEqual(len(finding_lines), 2)
        self.assertIn("missing field 'source' (#2)", finding_lines[0])
        self.assertIn("names field #1 'matchId'", finding_lines[1])
        self.assertIn("  RPC service: app.TrainingService", output)
        self.assertNotIn("\n      ", output)
        self.assertIn("Rule: maze:buf-field-same-name", output)
        self.assertIn("Note: Replica comparison; client/server roles are unresolved.", output)
        self.assertNotIn("Tool message:", output)
        self.assertNotIn("analysis -> history", output)
        debug = StringIO()
        TextReporter(view=ReportView.DEBUG, width=160).render(report, stream=debug)
        self.assertIn("Rule: maze:buf-field-same-name", debug.getvalue())
        self.assertIn("Tool message: " + messages[1][1], debug.getvalue())
        self.assertEqual(result.to_dict(), evidence)
        self.assertEqual(report.error_count, 2)

    def test_source_with_colon_is_context_not_a_detail_label(self) -> None:
        source = 'String url = "http: //payments";'
        finding = Violation(
            severity=Severity.WARNING,
            file="Client.java",
            line_number=7,
            line_content=source,
            issue="Review this endpoint.",
        )
        output = StringIO()
        TextReporter(view=ReportView.DETAILED, width=160).render(
            AnalysisReport((ValidationResult(validator_name="Endpoint", violations=(finding,)),)),
            stream=output,
        )
        self.assertIn(f"  7 │ {source}", output.getvalue())
        self.assertNotIn("   = Note: " + source, output.getvalue())

    def test_relative_locations_preserve_context_and_details_without_mutating_json(self):
        finding = Violation(
            severity=Severity.WARNING,
            file="/source/orders/Client.java",
            line_number=7,
            line_content="call();",
            issue="Review this call.",
            details=("Consumer: orders", "Execution frequency is unknown."),
            rule_id="rest.example",
        )
        cycle = Violation(
            severity=Severity.WARNING,
            file="Topology Graph",
            line_number=0,
            line_content="orders -> payments -> orders",
            issue="Cyclic dependency.",
            details=("Services: orders, payments",),
        )
        report = AnalysisReport(
            (ValidationResult(validator_name="Check", violations=(finding, cycle)),)
        )
        evidence = finding.to_dict()
        output = StringIO()
        TextReporter(source_root=Path("/source"), view=ReportView.DETAILED).render(
            report, stream=output
        )
        text = output.getvalue()
        self.assertIn("warning: [rest.example] Review this call.", text)
        self.assertIn("╭─ orders/Client.java:7", text)
        self.assertNotIn("/source/", text)
        self.assertIn("Consumer: orders", text)
        self.assertIn("Note: Execution frequency is unknown.", text)
        self.assertIn("  7 │ call();", text)
        self.assertNotIn("--> Topology Graph", text)
        self.assertIn("Services: orders, payments", text)
        self.assertIn("orders -> payments -> orders", text)
        self.assertNotIn("--> Topology Graph", text)
        self.assertEqual(finding.to_dict(), evidence)

    def test_no_color_environment_overrides_explicit_color(self):
        report = AnalysisReport(
            (ValidationResult(validator_name="Check", failure_reason="Unavailable"),)
        )
        output = StringIO()
        with patch.dict("os.environ", {"NO_COLOR": "1"}):
            TextReporter(use_color=True).render(report, stream=output)
        self.assertNotIn("\033[", output.getvalue())
        self.assertIn("0 findings (0 errors, 0 warnings, 0 informational)", output.getvalue())
        self.assertIn("Affected checks: Check", output.getvalue())


class EnergyHeuristicReportTests(unittest.IsolatedAsyncioTestCase):
    async def test_graph_and_loop_warnings_never_become_energy_estimates_in_any_view(self):
        from orchestrator.core.communication.http import RestExtraction, RestOperation
        from orchestrator.core.communication.topology import ServiceCall
        from orchestrator.core.discovery.services import Service
        from orchestrator.core.java.models import HttpReceiverKind, JavaLoopCall, JavaResponseKind
        from orchestrator.pipeline.analysis import analyze
        from orchestrator.pipeline.policy import DecisionPolicy
        from tests.support.models import application_model

        model = application_model(
            services=tuple(Service(name, name) for name in ("a", "b", "c")),
            calls=(
                ServiceCall("a", "b", Path("a/Client.java"), 2, "resttemplate"),
                ServiceCall("b", "c", Path("b/Client.java"), 1, "resttemplate"),
            ),
            rest=RestExtraction(
                (
                    RestOperation(
                        "a",
                        "b",
                        "a/Client.java",
                        2,
                        "GET",
                        "/items",
                        response_kind=JavaResponseKind.CALL,
                        receiver=HttpReceiverKind.SUPPORTED,
                        call_name="getForObject",
                    ),
                ),
                loops=(JavaLoopCall("a", "a/Client.java", 2, "getForObject", 0),),
            ),
            source_files={
                "a/Client.java": 'for (String id : ids) {\nrest.getForObject("http://b/items", String.class);\n}'
            },
        )
        pillars = tuple(
            [await analyze(model, pillar, chain_length=3, hub_degree=1) for pillar in Pillar]
        )
        logical = pillars[0]
        for check in ("graph.message_chains", "graph.hublike_dependency", "graph.chatty_calls"):
            result = next(row for row in logical.analysis.results if row.check_id == check)
            self.assertTrue(result.violations)
            for finding in result.violations:
                self.assertIs(finding.severity, Severity.WARNING)
                self.assertIn("candidate", finding.issue.lower())
        loop = next(row for row in logical.analysis.results if row.check_id == "graph.chatty_calls")
        self.assertIn("energy cost are unknown", loop.violations[0].issue)
        self.assertEqual(logical.analysis_settings.chain_length, 3)
        self.assertEqual(logical.analysis_settings.hub_degree, 1)
        decision = DecisionPolicy(expected_settings=logical.analysis_settings).evaluate(pillars)
        self.assertTrue(decision.allowed)
        with TemporaryDirectory() as temporary:
            for mode in ("report", "enforce"):
                saved = []
                for view in ReportView:
                    directory = Path(temporary) / mode / view.value
                    write_report(
                        pillars,
                        decision,
                        directory,
                        target_name="static heuristics",
                        view=view,
                        policy_mode=mode,
                    )
                    payload = json.loads((directory / "report.json").read_text())
                    saved.append(payload)
                    self.assertEqual(len(payload["reports"]), 3)
                    self.assertEqual(
                        {row["pillar"] for row in payload["reports"]},
                        {"logical", "security", "energy"},
                    )
                    energy = next(row for row in payload["reports"] if row["pillar"] == "energy")
                    self.assertEqual(energy["status"], "NOT_IMPLEMENTED")
                    self.assertTrue(energy["reason"])
                    self.assertEqual(energy["results"], [])
                    for field in (
                        "metrics",
                        "errors",
                        "warnings",
                        "analysis_settings",
                        "logical_scope",
                    ):
                        self.assertIsNone(energy[field])
                    text = (directory / "report.txt").read_text()
                    markdown = (directory / "summary.md").read_text()
                    self.assertRegex(text, r"energy\s+NOT_IMPLEMENTED")
                    self.assertIn("| energy | NOT_IMPLEMENTED |", markdown)
                    self.assertEqual(payload["decision"], decision.to_dict())
                    self.assertNotRegex(
                        json.dumps(payload) + text + markdown,
                        r"(?i)\b\d+(?:\.\d+)?\s*(?:J|kJ|mJ|W|kW|Wh|kWh|joules?|watts?)\b|\benergy[\s_-]+(?:score|estimate|consumption|regression[\s_-]+threshold)\s*[:=]\s*\d",
                    )
                self.assertTrue(all(row == saved[0] for row in saved))
