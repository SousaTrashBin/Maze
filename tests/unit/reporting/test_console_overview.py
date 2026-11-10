"""Compact console output preserves evidence without printing every source frame."""

import os
import unittest
from dataclasses import asdict, replace
from io import StringIO
from unittest.mock import patch

from rich.cells import cell_len
from rich.text import Text

from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.presentation import (
    FindingPresentation,
    ReportEntity,
    ReportFragment,
    SourceExcerpt,
)
from orchestrator.core.results import AnalysisReport, Severity, ValidationResult, Violation
from orchestrator.reporting.grouping import ReportView
from orchestrator.reporting.terminal import TextReporter
from orchestrator.reporting.view_model import report_view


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

    def test_sections_prioritize_concerns_without_reassigning_group_ids_or_severity(self):
        finding = sample_report(1).results[0].violations[0]
        analysis = AnalysisReport(
            tuple(
                ValidationResult(
                    validator_name=check,
                    check_id=check,
                    violations=(replace(finding, severity=severity),),
                )
                for check, severity in (
                    ("infra.hardcoded_endpoints", Severity.ERROR),
                    ("graph.chatty_calls", Severity.WARNING),
                    ("contract.rest_compatibility", Severity.WARNING),
                )
            )
        )
        before = asdict(analysis)
        model = report_view(analysis, ReportView.OVERVIEW)
        output = render(analysis)
        headings = (
            "Contract and correctness concerns",
            "Architecture and protection concerns",
            "Destination inventory",
        )
        self.assertEqual(sorted(map(output.index, headings)), list(map(output.index, headings)))
        for review in model.groups:
            self.assertIn(review.group_id + " " + review.group.severity.value + ":", output)
        self.assertGreater(output.index("G001 ERROR:"), output.index("G002 WARNING:"))
        self.assertEqual(asdict(analysis), before)

    def test_limits_follow_blocks_and_preserve_skipped_reasons_and_distinct_location_counts(self):
        analysis = sample_report(1)
        check = replace(
            analysis.results[0],
            coverage=(CoverageIssue(CoverageReason.UNKNOWN_SCHEMA, "Client.java", 3, "Detail"),),
        )
        analysis = replace(
            analysis,
            results=(
                check,
                replace(check, validator_name="Other", violations=()),
                ValidationResult(validator_name="Evolution", skipped_reason="No baseline"),
            ),
        )
        output = render(analysis)
        self.assertLess(output.index("G001"), output.index("Analysis limits"))
        self.assertEqual(output.count("Unresolved payload, media or routing evidence"), 1)
        self.assertIn("1 location(s)", output)
        self.assertIn("Skipped: Evolution", output)
        self.assertIn("No baseline", output)
        self.assertNotIn("Client.java:3: Detail", output)

    def test_paths_wrap_at_separators_without_losing_characters_or_coordinates(self):
        paths = (
            "services/注文 service/src/main/java/very/long/package/OrdersController.java:123",
            r"C:\services\orders\src\main\java\a\long\package\OrdersController.java:123",
            "services/" + "x" * 150 + ".java:123",
        )
        for width in (60, 80, 120):
            for path in paths:
                with self.subTest(width=width, path=path):
                    output = StringIO()
                    TextReporter(width=width)._path_line("Source", path, output)
                    lines = output.getvalue().splitlines()
                    reconstructed = lines[0].removeprefix("  Source: ") + "".join(
                        line.lstrip() for line in lines[1:]
                    )
                    self.assertEqual(path, reconstructed)
                    self.assertTrue(all(cell_len(line) <= width for line in lines))
                    if width == 60 and path == paths[0]:
                        self.assertTrue(lines[0].endswith("/"))

    def test_review_limits_are_shared_but_conditional_observations_stay_local(self):
        analysis = sample_report(2)
        findings = tuple(
            replace(f, issue=f"Conditional destination {i}; symbolic path remains uncertain.")
            for i, f in enumerate(analysis.results[0].violations)
        )
        analysis = replace(analysis, results=(replace(analysis.results[0], violations=findings),))
        output = render(analysis)
        self.assertEqual(output.count("runtime reachability"), 1)
        for finding in findings:
            self.assertIn(finding.issue, output)
        self.assertIn("Review:", output)

    def test_only_exact_typed_endpoint_boilerplate_is_omitted_from_overview(self):
        analysis = sample_report(1)
        original = analysis.results[0].violations[0]
        destination = "http://orders:80"
        finding = replace(
            original,
            issue=f"Hardcoded destination coupling: outbound HTTP call uses {destination}.",
            presentation=replace(
                original.presentation,
                identity=(original.file, "2", "1", destination, "proven"),
                entities=(ReportEntity("Destination", destination),),
            ),
        )
        for suffix in ("", " Custom routing note."):
            analysis = replace(
                analysis,
                results=(
                    replace(
                        analysis.results[0],
                        violations=(replace(finding, issue=finding.issue + suffix),),
                    ),
                ),
            )
            overview = render(analysis)
            self.assertIn(destination, overview)
            self.assertEqual("Hardcoded destination coupling" in overview, bool(suffix))
            detailed = render(analysis, ReportView.DETAILED)
            self.assertIn(finding.issue + suffix, detailed)

    def test_blocks_preserve_emphasis_in_titles_and_observations(self):
        original = sample_report(1).results[0].violations[0]
        message = "Type differs: boolean versus java.lang.String"
        for title in (message, "Declared types differ"):
            with self.subTest(title=title):
                finding = replace(
                    original,
                    issue=message,
                    presentation=replace(
                        original.presentation,
                        title=title,
                        message=(
                            ReportFragment("Type differs: "),
                            ReportFragment("boolean", emphasis=True),
                            ReportFragment(" versus "),
                            ReportFragment("java.lang.String", emphasis=True),
                        ),
                    ),
                )
                analysis = AnalysisReport(
                    (
                        ValidationResult(
                            validator_name="Types", check_id="custom", violations=(finding,)
                        ),
                    )
                )
                output = StringIO()
                with patch.dict(os.environ):
                    os.environ.pop("NO_COLOR", None)
                    TextReporter(use_color=True, width=180).render(analysis, stream=output)
                styled = Text.from_ansi(output.getvalue())
                for value in ("boolean", "java.lang.String"):
                    start = styled.plain.index(value)
                    self.assertTrue(
                        any(
                            span.start <= start
                            and span.end >= start + len(value)
                            and span.style.bold
                            and span.style.color is not None
                            and span.style.color.number == 9
                            for span in styled.spans
                        )
                    )
