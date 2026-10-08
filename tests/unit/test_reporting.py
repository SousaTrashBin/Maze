"""Presentation filters must preserve findings, failures and underlying evidence."""

import json
import os
import unittest
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from orchestrator.cli.reporting import TextReporter
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.diagnostics import buf_message
from orchestrator.core.models import AnalysisReport, Severity, ValidationResult, Violation
from orchestrator.pipeline.models import Pillar, PillarReport, PillarStatus
from orchestrator.pipeline.reporting import write_pillar


class ReportingTests(unittest.TestCase):
    def test_saved_reports_share_findings_and_preserve_coverage_evidence(self) -> None:
        analysis = AnalysisReport(
            (
                ValidationResult(
                    validator_name="REST compatibility",
                    violations=(
                        Violation(
                            severity=Severity.ERROR,
                            file="/source/orders/Client.java",
                            line_number=8,
                            line_content='String evidence = "```";',
                            issue="Producer does not declare this route.",
                            rule_id="rest.missing_route",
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
            directory = Path(temporary)
            write_pillar(report, directory, source_root=Path("/source"))
            text = (directory / "report.txt").read_text()
            markdown = (directory / "summary.md").read_text()
            self.assertIn("rule: rest.missing_route", text)
            self.assertIn("--> orders/Client.java:8", text)
            self.assertIn(text.strip(), markdown)
            self.assertIn("````text\n", markdown)
            self.assertIn("<summary>Coverage and analysis limits</summary>", markdown)
            self.assertIn("Unknown response shape", markdown)
            self.assertNotIn("Unknown response shape", text)
            self.assertEqual(json.loads((directory / "report.json").read_text()), report.to_dict())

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
        TextReporter().render(report, stream=normal)
        output = normal.getvalue()
        self.assertIn("error: Finding ERROR\n  --> Client.java:10", output)
        self.assertIn("warning: Finding WARNING\n  --> Client.java:10", output)
        self.assertIn("error: Analysis incomplete: Scanner unavailable", output)
        self.assertIn("Analysis failed · 2 errors · 1 warning", output)
        self.assertIn("Analysis failed", output)
        self.assertIn("   |\n   | call();\n   |     next();", output)
        for hidden in ("info:", "coverage:", "Bounded policy", "Clean", "No baseline", "\033["):
            self.assertNotIn(hidden, output)

        debug = StringIO()
        TextReporter(debug=True).render(report, stream=debug)
        for visible in (
            "info:",
            "reason: UNKNOWN_SCHEMA",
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
        self.assertIn("\033[91merror\033[0m", output.getvalue())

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
                    rule_id=f"buf.{rule}",
                    tool_message=message,
                )
                for rule, message in messages
            ),
        )
        evidence = result.to_dict()
        report = AnalysisReport((result,))
        normal = StringIO()
        TextReporter().render(report, stream=normal)
        output = normal.getvalue()
        self.assertIn("--> history/src/main/proto/training.proto", output)
        self.assertNotIn("training.proto:0", output)
        self.assertIn("missing field 'source' (#2)", output)
        self.assertIn("names field #1 'matchId'", output)
        self.assertIn("schema comparison: history against reference analysis", output)
        self.assertIn("rpc service: app.TrainingService", output)
        finding_lines = [line for line in output.splitlines() if line.startswith("error:")]
        self.assertEqual(len(finding_lines), 2)
        self.assertIn("missing field 'source' (#2)", finding_lines[0])
        self.assertIn("names field #1 'matchId'", finding_lines[1])
        self.assertIn("   = rpc service: app.TrainingService", output)
        self.assertNotIn("\n      ", output)
        self.assertIn("rule: buf.FIELD_SAME_NAME", output)
        self.assertIn("note: Replica comparison; client/server roles are unresolved.", output)
        self.assertNotIn("Tool message:", output)
        self.assertNotIn("analysis -> history", output)
        debug = StringIO()
        TextReporter(debug=True).render(report, stream=debug)
        self.assertIn("rule: buf.FIELD_SAME_NAME", debug.getvalue())
        self.assertIn("tool message: " + messages[1][1], debug.getvalue())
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
        TextReporter().render(
            AnalysisReport((ValidationResult(validator_name="Endpoint", violations=(finding,)),)),
            stream=output,
        )
        self.assertIn(f"   | {source}", output.getvalue())
        self.assertNotIn("   = note: " + source, output.getvalue())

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
        TextReporter(source_root=Path("/source")).render(report, stream=output)
        text = output.getvalue()
        self.assertIn("warning: Review this call.", text)
        self.assertIn("--> orders/Client.java:7", text)
        self.assertNotIn("/source/", text)
        self.assertIn("consumer: orders", text)
        self.assertIn("note: Execution frequency is unknown.", text)
        self.assertIn("   |\n   | call();", text)
        self.assertIn("scope: service topology", text)
        self.assertIn("services: orders, payments", text)
        self.assertIn("path: orders -> payments -> orders", text)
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
        self.assertIn("Analysis failed · 1 error · 0 warnings", output.getvalue())
