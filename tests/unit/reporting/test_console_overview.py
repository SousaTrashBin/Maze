"""Compact console output preserves evidence without printing every source frame."""

import unittest
from dataclasses import asdict, replace
from io import StringIO

from rich.text import Text

from orchestrator.core.presentation import FindingPresentation, ReportEntity, SourceExcerpt
from orchestrator.core.results import AnalysisReport, Severity, ValidationResult, Violation
from orchestrator.reporting.grouping import ReportView
from orchestrator.reporting.terminal import TextReporter


def sample_report(count=22):
    findings = tuple(
        Violation(
            severity=Severity.WARNING,
            file=f"service/src/Example{i}.java",
            line_number=2,
            line_content="dangerous();",
            issue=f"Observation {i}",
            rule_id="maze:endpoints-configurable",
            presentation=FindingPresentation(
                identity=(str(i),),
                title=f"Finding {i}",
                category="endpoint",
                entities=(ReportEntity("Service", "service"),),
                sources=(
                    SourceExcerpt(
                        f"service/src/Example{i}.java",
                        1,
                        "class Example {\n dangerous();\n}",
                        "service",
                        2,
                    ),
                ),
            ),
        )
        for i in range(count)
    )
    return AnalysisReport(
        (
            ValidationResult(
                validator_name="Endpoints",
                check_id="infra.hardcoded_endpoints",
                violations=findings,
            ),
        )
    )


def render(report, view=ReportView.OVERVIEW, width=120):
    output = StringIO()
    TextReporter(view=view, width=width).render(report, stream=output)
    return Text.from_ansi(output.getvalue()).plain


class ConsoleOverviewTests(unittest.TestCase):
    def test_grouped_findings_keep_source_association_without_duplicate_frames(self):
        report = sample_report(2)
        findings = tuple(
            replace(f, presentation=replace(f.presentation, identity=("shared",)))
            for f in report.results[0].violations
        )
        report = replace(report, results=(replace(report.results[0], violations=findings),))
        output = render(report, ReportView.DETAILED)
        self.assertEqual(output.count("dangerous();"), 2)
        individual = output.split("Individual findings", 1)[1]
        self.assertIn("Source: service/src/Example0.java:2", individual)
        self.assertIn("Source: service/src/Example1.java:2", individual)

    def test_overview_shows_every_group_without_snippets_or_repeated_help(self):
        report = sample_report(110)
        before = asdict(report)
        output = render(report)
        self.assertIn("Completed", output)
        self.assertIn("110 issue groups", output)
        self.assertIn("G001", output)
        self.assertIn("G110", output)
        self.assertNotIn("dangerous();", output)
        self.assertNotIn("Help:", output)
        self.assertEqual(asdict(report), before)
        reversed_report = replace(
            report,
            results=(
                replace(
                    report.results[0], violations=tuple(reversed(report.results[0].violations))
                ),
            ),
        )
        self.assertEqual(output, render(reversed_report))

    def test_group_ids_are_shared_with_detailed_and_debug_views(self):
        report = sample_report(2)
        for view in ReportView:
            output = render(report, view)
            self.assertIn("G001", output)
            self.assertIn("G002", output)
        self.assertIn("dangerous();", render(report, ReportView.DETAILED))

    def test_repeated_analyzer_failures_show_one_cause_with_all_affected_checks(self):
        reason = "Required provider selections are unresolved."
        report = AnalysisReport(
            tuple(
                ValidationResult(validator_name=name, check_id=name, failure_reason=reason)
                for name in ("API versioning", "Provider drift", "REST compatibility")
            )
        )
        output = render(report)
        self.assertEqual(output.count(reason), 1)
        self.assertIn("Incomplete", output)
        for name in ("API versioning", "Provider drift", "REST compatibility"):
            self.assertIn(name, output)
        self.assertNotIn("Run         Completed", output)

    def test_narrow_output_wraps_and_source_control_characters_are_escaped(self):
        report = sample_report(1)
        finding = replace(report.results[0].violations[0], issue="unsafe\x1b[2J\rmessage")
        report = replace(report, results=(replace(report.results[0], violations=(finding,)),))
        for width in (60, 88, 120):
            output = render(report, width=width)
            self.assertNotIn("\x1b", output)
            self.assertNotIn("\r", output)
            self.assertIn("G001", output)
            self.assertTrue(all(len(line) <= width for line in output.splitlines()))

    def test_no_checks_does_not_look_like_a_clean_scan(self):
        output = render(AnalysisReport(()))
        self.assertIn("Unavailable", output)
        self.assertNotIn("Run         Completed", output)
