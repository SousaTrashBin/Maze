"""Human views condense evidence without changing findings or policy."""

import unittest
from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from orchestrator.core.presentation import FindingPresentation, SourceExcerpt
from orchestrator.core.results import AnalysisReport, Severity, ValidationResult, Violation
from orchestrator.core.rules import RULES, RuleId, external_rule_id, rule_definition
from orchestrator.core.source import source_excerpt
from orchestrator.reporting.grouping import ReportView, issue_groups
from orchestrator.reporting.markdown import MarkdownReporter
from orchestrator.reporting.snippets import source_frames
from orchestrator.reporting.terminal import TextReporter


class HumanReportTests(unittest.TestCase):
    def test_catalog_has_unique_ids_and_consistent_titles(self) -> None:
        self.assertEqual(set(RULES), set(RuleId))
        for key, definition in RULES.items():
            self.assertRegex(key, r"^maze:[a-z0-9]+(?:-[a-z0-9]+)*$")
            if key == RuleId.OBSERVABILITY_DECLARATION:
                self.assertEqual(definition.title, "Local observability declaration")
            else:
                self.assertIn(" should ", definition.title)
            self.assertTrue(definition.help)
        self.assertEqual(external_rule_id("buf", "FIELD_NO_DELETE"), "maze:buf-field-no-delete")
        self.assertEqual(rule_definition("custom:unknown").priority, 1000)
        with self.assertRaises(ValueError):
            external_rule_id("buf", "../unsafe")

    def test_overview_is_bounded_and_detailed_retains_evidence(self) -> None:
        findings = tuple(
            Violation(
                severity=Severity.ERROR,
                file=f"s{i}/Client.java",
                line_number=3,
                line_content=f"call{i}();",
                issue=f"Distinct mismatch {i % 5}.",
                rule_id=RuleId.REST_RESPONSE,
                presentation=FindingPresentation(
                    identity=("consumer", "producer", "GET", "/items"),
                    title="Consumer and producer disagree.",
                    category="response shape",
                    sources=(SourceExcerpt(f"s{i}/Client.java", 3, f"call{i}();", f"s{i}"),),
                ),
            )
            for i in range(8)
        )
        report = AnalysisReport((ValidationResult(validator_name="REST", violations=findings),))
        before = tuple(r.to_dict() for r in report.results)
        out = StringIO()
        TextReporter(width=100).render(report, stream=out)
        text = out.getvalue()
        self.assertEqual(text.count("╭─"), 0)
        self.assertEqual(text.count("Distinct mismatch"), 1)
        self.assertIn("4 more observations", text)
        self.assertIn("+5 more locations; --view detailed", text)
        self.assertIn("8 findings", text)
        self.assertIn("maze:rest-response-compatible", text)
        self.assertNotIn("Help:", text)
        self.assertNotIn("extra:", text)
        detail = StringIO()
        TextReporter(view=ReportView.DETAILED).render(report, stream=detail)
        markdown = MarkdownReporter().render(report, ReportView.DETAILED)
        for i in range(8):
            self.assertIn(f"call{i}();", detail.getvalue())
            self.assertIn(f"call{i}();", markdown)
        compact_md = MarkdownReporter().render(report)
        self.assertNotIn("```text", compact_md)
        self.assertIn("5 more locations", compact_md)
        self.assertIn("4 more observations", compact_md)
        self.assertEqual(tuple(r.to_dict() for r in report.results), before)
        self.assertEqual(report.exit_code, 1)

    def test_severity_then_catalog_priority_with_stable_ties(self) -> None:
        findings = tuple(
            Violation(
                severity=severity,
                file="a.java",
                line_number=1,
                line_content="x",
                issue=str(rule),
                rule_id=rule,
            )
            for severity, rule in (
                (Severity.WARNING, RuleId.JSON_VALIDATION),
                (Severity.ERROR, RuleId.JSON_VALIDATION),
                (Severity.WARNING, RuleId.REST_RESPONSE),
                (Severity.WARNING, RuleId.SHARED_DATABASE),
            )
        )
        report = AnalysisReport((ValidationResult(validator_name="mixed", violations=findings),))
        ordered = [g.findings[0].rule_id for g in issue_groups(report)]
        self.assertEqual(
            ordered,
            [
                RuleId.JSON_VALIDATION,
                RuleId.REST_RESPONSE,
                RuleId.SHARED_DATABASE,
                RuleId.JSON_VALIDATION,
            ],
        )
        reverse = replace(
            report, results=(replace(report.results[0], violations=tuple(reversed(findings))),)
        )
        self.assertEqual(issue_groups(report), issue_groups(reverse))

    def test_source_context_is_retained_with_real_focus(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "Client.java"
            path.write_text("one\ntwo\ncall();\nfour\nfive\nsix\n")
            excerpts = source_excerpt(root, "Client.java", 3)
            self.assertEqual(excerpts[0].line, 1)
            self.assertEqual(excerpts[0].highlight_line, 3)
            self.assertEqual(excerpts[0].content, "one\ntwo\ncall();\nfour\nfive")
            self.assertEqual(source_excerpt(root, "../outside", 1), ())
            path.write_text("changed\n")
            report = AnalysisReport(
                (
                    ValidationResult(
                        validator_name="REST",
                        violations=(
                            Violation(
                                severity=Severity.ERROR,
                                file="Client.java",
                                line_number=3,
                                line_content="",
                                issue="Mismatch.",
                                rule_id=RuleId.REST_RESPONSE,
                                presentation=FindingPresentation(
                                    identity=None,
                                    title="Mismatch.",
                                    category="response",
                                    sources=excerpts,
                                ),
                            ),
                        ),
                    ),
                )
            )
            output = StringIO()
            TextReporter(source_root=root, view=ReportView.DETAILED).render(report, stream=output)
            self.assertIn("call();", output.getvalue())
            self.assertNotIn("changed", output.getvalue())

    def test_ascii_fallback_and_no_color(self) -> None:
        report = AnalysisReport(
            (
                ValidationResult(
                    validator_name="test",
                    violations=(
                        Violation(
                            severity=Severity.WARNING,
                            file="a.py",
                            line_number=1,
                            line_content="call()",
                            issue="Review.",
                        ),
                    ),
                ),
            )
        )

        class DumbTerminal(StringIO):
            def isatty(self) -> bool:
                return True

        out = DumbTerminal()
        with patch.dict("os.environ", {"TERM": "dumb", "NO_COLOR": "1"}):
            TextReporter(use_color=True, width=48, view=ReportView.DETAILED).render(
                report, stream=out
            )
        self.assertNotIn("\033[", out.getvalue())
        self.assertNotIn("│", out.getvalue())
        self.assertNotIn("╭", out.getvalue())
        self.assertIn("call()", out.getvalue())

    def test_source_context_does_not_expand_configuration_secrets(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "application.properties").write_text(
                "password=unrelated-secret\nendpoint=http://localhost:9000\ntoken=unrelated-token\n"
            )
            excerpts = source_excerpt(root, "application.properties", 2)
            self.assertEqual(excerpts[0].line, 2)
            self.assertEqual(excerpts[0].content, "endpoint=http://localhost:9000")
            self.assertNotIn("unrelated-secret", str(excerpts))

    def test_overview_counts_omitted_lines_and_keeps_the_known_focus(self) -> None:
        source = SourceExcerpt(
            "Client.java", 1, "\n".join(f"line{i}" for i in range(1, 14)), "consumer", 11
        )
        finding = Violation(
            severity=Severity.ERROR,
            file="Client.java",
            line_number=11,
            line_content="",
            issue="Mismatch.",
            rule_id=RuleId.REST_RESPONSE,
            presentation=FindingPresentation(
                identity=None, title="Mismatch.", category="response", sources=(source,)
            ),
        )
        report = AnalysisReport((ValidationResult(validator_name="REST", violations=(finding,)),))
        out = StringIO()
        TextReporter().render(report, stream=out)
        self.assertNotIn("line11", out.getvalue())
        self.assertIn("Client.java:11", out.getvalue())
        full = StringIO()
        TextReporter(view=ReportView.DETAILED).render(report, stream=full)
        self.assertIn("line11", full.getvalue())
        detailed = MarkdownReporter().render(report, ReportView.DETAILED)
        for i in range(1, 14):
            self.assertIn(f"{i} | line{i}", detailed)

    def test_ascii_stream_never_requires_a_font_or_unicode_encoding(self) -> None:
        class AsciiStream(StringIO):
            @property
            def encoding(self) -> str:
                return "ascii"

        report = AnalysisReport(
            (
                ValidationResult(
                    validator_name="test",
                    violations=(
                        Violation(
                            severity=Severity.WARNING,
                            file="a.py",
                            line_number=1,
                            line_content="call()",
                            issue="Review → fix.",
                        ),
                    ),
                ),
            )
        )
        output = AsciiStream()
        TextReporter().render(report, stream=output)
        output.getvalue().encode("ascii")
        self.assertIn("a.py:1", output.getvalue())
        detail = AsciiStream()
        TextReporter(view=ReportView.DETAILED).render(report, stream=detail)
        detail.getvalue().encode("ascii")
        self.assertIn("call()", detail.getvalue())
        self.assertNotIn("│", output.getvalue())

    def test_matching_context_orders_highlighted_lines_deterministically(self) -> None:
        first = SourceExcerpt("Client.java", 1, "first\nsecond", highlight_line=1)
        second = replace(first, highlight_line=2)
        for sources in ((first, second), (second, first)):
            self.assertEqual(
                tuple(s.highlight_line for s in source_frames(sources)[0].sources),
                (1, 2),
            )

    def test_exact_annotation_spans_do_not_expand_to_neighboring_methods(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "Client.java").write_text(
                'previous();\n@GET\n@Path(\n  "/missing"\n)\n@Retry\nnext();\n'
            )
            span = source_excerpt(root, "Client.java", 3, end_line=5)
            self.assertEqual(span[0].line, 3)
            self.assertEqual(span[0].content, '@Path(\n  "/missing"\n)')
            self.assertEqual(source_excerpt(root, "Client.java", 3, end_line=2), ())
            self.assertEqual(source_excerpt(root, "Client.java", 3, end_line=20), ())

    def test_retained_source_coordinates_reject_malformed_values(self) -> None:
        for file, line, content, label, focus in (
            ("a.java", True, "@GET", "consumer", None),
            ("a.java", 1, 42, "consumer", None),
            ("a.java", 1, "@GET", None, None),
            ("a.java", 1, "@GET", "consumer", True),
        ):
            with self.subTest(line=line, content=content, label=label, focus=focus):
                with self.assertRaises(TypeError):
                    SourceExcerpt(file, line, content, label, focus)
