"""Retained source frames are positioned, portable, complete and presentation-only."""

import unittest
from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from rich.text import Text

from orchestrator.core.discovery.services import Service
from orchestrator.core.persistence.sqlite import sqlite_references
from orchestrator.core.presentation import (
    FindingPresentation,
    ReportFragment,
    ResponseComparison,
    SourceExcerpt,
)
from orchestrator.core.results import AnalysisReport, Severity, ValidationResult, Violation
from orchestrator.core.source import source_excerpt
from orchestrator.reporting.grouping import ReportView
from orchestrator.reporting.markdown import MarkdownReporter
from orchestrator.reporting.snippets import finding_message
from orchestrator.reporting.terminal import TextReporter


class SourcePresentationTests(unittest.TestCase):
    def test_buf_quote_styling_removes_only_standard_overview_guidance(self):
        observation = (
            'Field "1" with name "count" on message "Reply" changed type from "string" to "int32".'
        )
        guidance = (
            " See https://developers.google.com/protocol-buffers/docs/proto3#updating"
            " for wire compatibility rules and"
            " https://developers.google.com/protocol-buffers/docs/proto3#json"
            " for JSON compatibility rules."
        )
        finding = Violation(
            severity=Severity.WARNING,
            file="consumer/shop.proto",
            line_number=0,
            line_content="shop.Shop",
            issue="gRPC schema mismatch: " + observation + guidance,
            rule_id="maze:buf-field-wire-json-compatible-type",
            tool_message=observation + guidance,
        )
        original = finding.to_dict()
        compact = finding_message(finding)
        self.assertEqual("".join(part.text for part in compact), observation)
        self.assertEqual(
            [part.text for part in compact if part.emphasis],
            ["1", "count", "Reply", "string", "int32"],
        )
        self.assertEqual(
            "".join(part.text for part in finding_message(finding, detailed=True)), finding.issue
        )
        other_rule = replace(finding, rule_id="custom.rule")
        self.assertEqual(finding_message(other_rule), (ReportFragment(finding.issue),))
        additional = replace(finding, issue=finding.issue + " Another constraint applies.")
        self.assertIn(guidance, "".join(p.text for p in finding_message(additional)))
        custom_url = replace(
            finding, issue="See https://example.com/contract for a required field."
        )
        self.assertEqual(finding_message(custom_url), (ReportFragment(custom_url.issue),))
        self.assertEqual(finding.to_dict(), original)
        self.assertIsNone(finding.presentation)

    def test_missing_response_type_preserves_original_message_without_guessing(self):
        finding = Violation(
            severity=Severity.ERROR,
            file="Client.java",
            line_number=5,
            line_content="",
            issue="producer success response 202 schema is incompatible with consumer Integer.",
            presentation=FindingPresentation(
                identity=None,
                title="Response mismatch",
                category="response shape",
                response=ResponseComparison(
                    "202", "application/json", "producer", "", "consumer", "Integer"
                ),
            ),
        )
        self.assertEqual(finding_message(finding), (ReportFragment(finding.issue),))
        self.assertEqual(
            finding_message(replace(finding, presentation=None)), finding_message(finding)
        )

    def test_emphasis_requires_captured_facts_matching_the_original_observation(self):
        finding = Violation(
            severity=Severity.ERROR,
            file="Item.java",
            line_number=1,
            line_content="",
            issue="boolean is incompatible with java.lang.String.",
        )
        self.assertEqual(finding_message(finding), (ReportFragment(finding.issue),))
        stale = replace(
            finding,
            presentation=FindingPresentation(
                identity=None,
                title="Mismatch",
                category="request shape",
                message=(ReportFragment("invented type", emphasis=True),),
            ),
        )
        self.assertEqual(finding_message(stale), finding_message(finding))
        markdown = MarkdownReporter().render(
            AnalysisReport((ValidationResult(validator_name="REST", violations=(stale,)),))
        )
        self.assertIn(finding.issue, markdown)
        self.assertNotIn("invented type", markdown)
        self.assertNotIn("**boolean**", markdown)

    def test_retained_source_survives_checkout_changes_and_long_lines_are_not_lost(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            source = "class Client { String endpoint = " + '"/path";' * 12 + " /* retained-end */ }"
            (root / "Client.java").write_text("// header\n" + source + "\n")
            excerpts = source_excerpt(root, "Client.java", 2)
            finding = Violation(
                severity=Severity.WARNING,
                file="Client.java",
                line_number=2,
                line_content="",
                issue="Review this declaration.",
                presentation=FindingPresentation(
                    identity=None,
                    title="Review this declaration.",
                    category="source",
                    sources=excerpts,
                ),
            )
            original = finding.to_dict()
            (root / "Client.java").write_text("changed\n")
            for view in ReportView:
                output = StringIO()
                TextReporter(width=48, view=view, source_root=root).render(
                    AnalysisReport(
                        (ValidationResult(validator_name="Test", violations=(finding,)),)
                    ),
                    stream=output,
                )
                plain = Text.from_ansi(output.getvalue()).plain
                if view is ReportView.OVERVIEW:
                    self.assertIn("Client.java:2", plain)
                    self.assertNotIn("retained-end", plain)
                    continue
                self.assertIn("╭─ Client.java:2", plain)
                self.assertIn("retained-end", plain)
                self.assertNotIn("changed", plain)
                snippet_lines = plain.split("╭─ Client.java:2\n")[1].split("╰─")[0].splitlines()
                self.assertNotIn("// header", plain)
                self.assertIn("2 │", snippet_lines[0])
                self.assertTrue(all("│" in line for line in snippet_lines if line.strip()))
                self.assertNotIn("3 │", plain)
                self.assertLessEqual(max(map(len, plain.splitlines())), 48)
            markdown = MarkdownReporter(root).render(
                AnalysisReport((ValidationResult(validator_name="Test", violations=(finding,)),)),
                ReportView.DETAILED,
            )
            self.assertIn("2 | " + source, markdown)
            self.assertEqual(finding.to_dict(), original)
            self.assertEqual(finding, replace(finding, presentation=None))
            self.assertEqual(source_excerpt(root, "../outside.java", 2), ())
            self.assertEqual(source_excerpt(root, "Client.java", 20), ())

    def test_sqlite_flow_declarations_exclude_unrelated_secrets_and_keep_yaml_positions(
        self,
    ) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for name in ("training", "analysis"):
                (root / name).mkdir()
            (root / "compose.yaml").write_text("""services:
  training:
    build: ./training
    environment: {PLATFORM_DB: /data/platform.db, PASSWORD: do-not-retain}
    volumes: ["./shared:/data"]
  analysis:
    build: ./analysis
    environment: ["PLATFORM_DB=/data/platform.db", "PASSWORD=do-not-retain"]
    volumes:
      - "${OTHER}:/other"
      - "./shared:/data"
""")
            references, gaps = sqlite_references(
                root, tuple(Service(n, n) for n in ("training", "analysis"))
            )
            self.assertEqual(gaps, ())
            self.assertEqual(len(references), 2)
            self.assertEqual({r.identity for r in references}, {"sqlite:bind:shared/platform.db"})
            sources = tuple(s for r in references for s in r.sources)
            self.assertNotIn("do-not-retain", str(sources))
            self.assertEqual({s.line for s in sources}, {4, 5, 8, 11})
            self.assertIn("PLATFORM_DB: /data/platform.db", sources[0].content)
            self.assertNotIn("${OTHER}", str(sources))

    def test_source_excerpts_require_real_coordinates(self) -> None:
        for line in (0, -1):
            with self.assertRaises(ValueError):
                SourceExcerpt("source.py", line, "call()")
        with self.assertRaises(TypeError):
            FindingPresentation(
                identity=None, title="Title", category="source", sources=("source.py",)
            )  # type: ignore[arg-type]

    def test_default_excerpt_keeps_only_the_finding_line(self):
        text = "before\ncall()\nafter\n"
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "app.py").write_text(text)
            for source in (root, {"app.py": text}):
                with self.subTest(source=source):
                    (excerpt,) = source_excerpt(source, "app.py", 2)
                    self.assertEqual((excerpt.line, excerpt.content), (2, "call()"))
                    (span,) = source_excerpt(source, "app.py", 2, end_line=3)
                    self.assertEqual((span.line, span.content), (2, "call()\nafter"))
