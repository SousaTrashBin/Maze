"""Compact console output preserves evidence without printing every source frame."""

import os
import re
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
from orchestrator.reporting.markdown import MarkdownReporter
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
    def test_markdown_ids_and_sections_match_terminal_without_reassigning_severity(self):
        original = sample_report(1).results[0].violations[0]
        analysis = AnalysisReport(
            tuple(
                ValidationResult(
                    validator_name=check,
                    check_id=check,
                    violations=(replace(original, severity=severity),),
                )
                for check, severity in (
                    ("infra.hardcoded_endpoints", Severity.ERROR),
                    ("graph.chatty_calls", Severity.WARNING),
                    ("contract.rest_compatibility", Severity.WARNING),
                )
            )
        )
        before = asdict(analysis)
        for view in ReportView:
            markdown = MarkdownReporter().render(analysis, view)
            model = report_view(analysis, view)
            for review in model.groups:
                self.assertIn(f"#### {review.group_id} {review.group.severity.value}:", markdown)
                self.assertIn(review.explanation.review, markdown)
                self.assertIn(review.explanation.review, render(analysis, view, width=240))
            self.assertEqual(len(re.findall(r"^#### G\d+ ", markdown, re.M)), len(model.groups))
        overview = MarkdownReporter().render(analysis)
        self.assertLess(overview.index("G002 WARNING:"), overview.index("G001 ERROR:"))
        self.assertEqual(
            overview,
            MarkdownReporter().render(replace(analysis, results=tuple(reversed(analysis.results)))),
        )
        large = MarkdownReporter().render(sample_report(110))
        self.assertEqual(len(re.findall(r"^#### G\d+ ", large, re.M)), 110)
        self.assertIn("G110 WARNING:", large)
        self.assertEqual(asdict(analysis), before)

    def test_markdown_overview_uses_terminal_evidence_limits_and_full_views_are_lossless(self):
        analysis = sample_report(8)
        peers = tuple(f"peer{i}" for i in range(20))
        findings = tuple(
            replace(
                f,
                presentation=replace(
                    f.presentation,
                    identity=("shared",),
                    entities=(ReportEntity("Peers", ", ".join(peers), peers),),
                ),
            )
            for f in analysis.results[0].violations
        )
        analysis = replace(analysis, results=(replace(analysis.results[0], violations=findings),))
        before = asdict(analysis)
        text = render(analysis)
        markdown = MarkdownReporter().render(analysis)
        for output in (text, markdown):
            self.assertIn("8 findings", output)
            self.assertEqual(output.count("Observation "), 1)
            self.assertIn("7 more observations", output)
            self.assertIn("5 more locations", output)
            self.assertIn("20 entries; --view detailed", output)
            self.assertNotIn("dangerous();", output)
        for view in (ReportView.DETAILED, ReportView.DEBUG):
            full = MarkdownReporter().render(analysis, view)
            for i in range(8):
                self.assertIn(f"Observation {i}", full)
                self.assertIn(f"Example{i}.java", full)
            for peer in peers:
                self.assertIn(peer, full)
            self.assertIn("dangerous();", full)
        self.assertEqual(asdict(analysis), before)

    def test_markdown_failures_are_early_and_consolidated_limits_follow_findings(self):
        analysis = sample_report(1)
        coverage = (
            CoverageIssue(CoverageReason.MISSING_GENERATION_INPUT, "provider", 0, "Unknown prefix"),
        )
        analysis = replace(
            analysis,
            results=(
                replace(analysis.results[0], coverage=coverage),
                ValidationResult(validator_name="Other", coverage=coverage),
                ValidationResult(validator_name="Schema", failure_reason="Tool unavailable"),
                ValidationResult(validator_name="REST", failure_reason="Tool unavailable"),
                ValidationResult(validator_name="Evolution", skipped_reason="No baseline"),
                ValidationResult(validator_name="Capture", failure_reason="Different tool failure"),
            ),
        )
        text = render(analysis, width=240)
        markdown = MarkdownReporter().render(analysis)
        self.assertLess(markdown.index("Tool unavailable"), markdown.index("G001"))
        self.assertLess(markdown.index("G001"), markdown.index("### Analysis limits"))
        self.assertEqual(markdown.count("Tool unavailable"), 1)
        for output in (text, markdown):
            self.assertLess(
                output.index("Different tool failure"), output.index("Tool unavailable")
            )
        reordered = replace(analysis, results=tuple(reversed(analysis.results)))
        self.assertEqual(text, render(reordered, width=240))
        self.assertEqual(markdown, MarkdownReporter().render(reordered))
        for output in (text, markdown):
            self.assertIn("1 location(s)", output)
            self.assertIn("Skipped: Evolution", output)
            self.assertIn("No baseline", output)
            self.assertIn("select --deployment-context when needed", output)
            self.assertNotIn("Unknown prefix", output)

    def test_markdown_retains_ids_paths_and_escaped_repository_text_in_every_view(self):
        analysis = sample_report(1)
        finding = analysis.results[0].violations[0]
        path = "services/注文 service/" + "long/" * 20 + "api file``.java"
        finding = replace(
            finding,
            file=path,
            issue="<script>alert(1)</script> **fake**",
            presentation=replace(finding.presentation, sources=()),
        )
        analysis = replace(analysis, results=(replace(analysis.results[0], violations=(finding,)),))
        for view in ReportView:
            markdown = MarkdownReporter().render(analysis, view)
            self.assertIn("#### G001 WARNING:", markdown)
            self.assertIn(path + ":2", markdown)
            self.assertNotIn("<script>", markdown)
            self.assertIn("&lt;script&gt;", markdown)
            self.assertIn(r"\*\*fake\*\*", markdown)
        for width in (60, 80, 120):
            output = render(analysis, width=width)
            self.assertNotIn("\x1b", output)
            self.assertTrue(all(cell_len(line) <= width for line in output.splitlines()))

    def test_markdown_completion_is_separate_from_findings_and_coverage(self):
        warning = sample_report(1).results[0].violations[0]
        cases = (
            (AnalysisReport(()), "Unavailable", "Partial"),
            (
                AnalysisReport((ValidationResult(validator_name="Clean"),)),
                "Completed",
                "No recorded gaps",
            ),
            (
                AnalysisReport(
                    (
                        ValidationResult(
                            validator_name="Errors",
                            violations=(replace(warning, severity=Severity.ERROR),),
                        ),
                    )
                ),
                "Completed",
                "No recorded gaps",
            ),
            (
                AnalysisReport(
                    (ValidationResult(validator_name="Scanner", failure_reason="Unavailable"),)
                ),
                "Incomplete",
                "Partial",
            ),
            (
                AnalysisReport(
                    (ValidationResult(validator_name="Evolution", skipped_reason="No baseline"),)
                ),
                "Completed",
                "Partial",
            ),
        )
        for analysis, state, coverage in cases:
            for view in ReportView:
                with self.subTest(state=state, view=view):
                    before = asdict(analysis)
                    markdown = MarkdownReporter().render(analysis, view)
                    self.assertIn(f"Run: **{state}**", markdown)
                    self.assertIn(f"Coverage: **{coverage}**", markdown)
                    self.assertNotIn("Analysis passed", markdown)
                    self.assertEqual(asdict(analysis), before)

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
