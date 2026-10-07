"""Presentation filters must preserve findings, failures and underlying evidence."""

import unittest
from io import StringIO

from orchestrator.cli.reporting import TextReporter
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.diagnostics import buf_message
from orchestrator.core.models import AnalysisReport, Severity, ValidationResult, Violation


class ReportingTests(unittest.TestCase):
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
        self.assertIn("[ERROR] Client.java:10 - Finding ERROR", output)
        self.assertIn("[WARNING] Client.java:10 - Finding WARNING", output)
        self.assertIn("[ERROR] Scanner - Analysis incomplete: Scanner unavailable", output)
        self.assertIn("Summary: 2 error(s), 1 warning(s).", output)
        self.assertIn("Validation failed", output)
        self.assertIn("    > call();\n    > next();", output)
        for hidden in ("[INFO]", "[COVERAGE", "Bounded policy", "Clean", "No baseline", "\033["):
            self.assertNotIn(hidden, output)

        debug = StringIO()
        TextReporter(debug=True).render(report, stream=debug)
        for visible in (
            "[INFO]",
            "[COVERAGE:UNKNOWN_SCHEMA]",
            "Bounded policy",
            "[PASSED] Clean",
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
        TextReporter(use_color=True).render(report, stream=output)
        self.assertIn("\033[91m[ERROR]\033[0m", output.getvalue())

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
        self.assertIn("history/src/main/proto/training.proto - gRPC schema mismatch", output)
        self.assertNotIn("training.proto:0", output)
        self.assertIn("missing field source (#2)", output)
        self.assertIn("uses field #1 named 'matchId'", output)
        self.assertIn("Schema comparison: history against reference analysis", output)
        self.assertIn("RPC service: app.TrainingService", output)
        finding_lines = [line for line in output.splitlines() if line.startswith("  [ERROR]")]
        self.assertEqual(len(finding_lines), 2)
        self.assertIn("missing field source (#2)", finding_lines[0])
        self.assertIn("uses field #1 named 'matchId'", finding_lines[1])
        self.assertIn("    > RPC service: app.TrainingService", output)
        self.assertNotIn("\n      ", output)
        self.assertNotIn("FIELD_SAME_NAME", output)
        self.assertNotIn("analysis -> history", output)
        debug = StringIO()
        TextReporter(debug=True).render(report, stream=debug)
        self.assertIn("Rule: buf.FIELD_SAME_NAME", debug.getvalue())
        self.assertEqual(result.to_dict(), evidence)
        self.assertEqual(report.error_count, 2)
