"""Human wording can be concise without deleting facts or changing policy."""

import json
import unittest
from dataclasses import asdict, replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.results import AnalysisReport, Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.pipeline.models import Pillar
from orchestrator.pipeline.policy import DecisionPolicy
from orchestrator.pipeline.reporting import write_report
from orchestrator.reporting.grouping import ReportView
from orchestrator.reporting.markdown import MarkdownReporter, prose
from orchestrator.reporting.snippets import concise_issue, concise_notes
from orchestrator.reporting.terminal import TextReporter
from tests.support.reports import reports


class ConciseDiagnosticTests(unittest.TestCase):
    def test_stock_caveats_are_hidden_in_human_views_and_retained_in_debug_and_json(self):
        cases = (
            (
                RuleId.FAN_OUT,
                "Hub-like dependency candidate: 'orders' calls 6 other services",
                "; responsibilities and runtime bottlenecks are not established.",
            ),
            (
                RuleId.FAN_IN,
                "Hub-like dependency candidate: 'orders' is called by 6 other services",
                "; responsibilities and runtime bottlenecks are not established.",
            ),
            (
                RuleId.CHAIN,
                "Message-chain candidate: dependency path includes 4 services (configured threshold).",
                " Execution order, latency and failure propagation are unknown.",
            ),
            (
                RuleId.LOOP_CALL,
                "Chatty-call candidate: HTTP GET to orders is inside an imperative loop",
                "; review batching. Iteration count, execution frequency and energy cost are unknown.",
            ),
            (
                RuleId.REST_METHOD,
                "REST method disagreement candidate: orders route family /orders/{id} does not declare POST",
                "; conditional destination and symbolic path remain uncertain.",
            ),
            (
                RuleId.CYCLE,
                "Cyclic service dependency detected",
                "; this does not prove a runtime deadlock.",
            ),
            (
                RuleId.HARDCODED_ENDPOINT,
                "Hardcoded destination coupling: nginx-routing uses http://orders:80",
                "; routing/configuration evidence does not establish an application call.",
            ),
            (
                RuleId.HEALTH_DECLARATION,
                "Health declaration review candidate: orders healthcheck is absent.",
                " Review whether this check is appropriate; runtime health is not established.",
            ),
        )
        for rule, fact, tail in cases:
            with self.subTest(rule=rule):
                finding = Violation(
                    severity=Severity.WARNING,
                    file="Source.java",
                    line_number=7,
                    line_content="source();",
                    issue=fact + tail,
                    rule_id=rule,
                )
                analysis = AnalysisReport(
                    (ValidationResult(validator_name="Check", violations=(finding,)),)
                )
                original = asdict(analysis)
                for view in ReportView:
                    text = StringIO()
                    TextReporter(view=view, width=240).render(analysis, stream=text)
                    markdown = MarkdownReporter().render(analysis, view)
                    for output, expected in (
                        (text.getvalue(), fact.rstrip(".")),
                        (markdown, prose(fact.rstrip("."))),
                    ):
                        if view is ReportView.DEBUG:
                            self.assertIn(tail.lstrip("; ").split(".")[0], output)
                        else:
                            self.assertNotIn(tail.lstrip("; ").split(".")[0], output)
                        self.assertIn(expected, output)
                        self.assertIn("Source.java:7", output)
                    self.assertEqual(asdict(analysis), original)
                self.assertEqual(finding.to_dict()["issue"], fact + tail)

    def test_unknown_or_extended_wording_and_actionable_coverage_are_preserved(self):
        finding = Violation(
            severity=Severity.WARNING,
            file="Source.java",
            line_number=7,
            line_content="",
            issue="Hub-like candidate; responsibilities and runtime bottlenecks are not established.",
            rule_id=RuleId.FAN_OUT,
        )
        self.assertEqual(concise_issue(replace(finding, rule_id="custom:rule")), finding.issue)
        extended = replace(finding, issue=finding.issue + " Verify the configured routing owner.")
        self.assertEqual(concise_issue(extended), extended.issue)
        pillars = list(reports(failure="Scanner failed"))
        logical = pillars[0]
        check = replace(
            logical.analysis.results[1],
            coverage=(
                CoverageIssue(
                    CoverageReason.UNKNOWN_SCHEMA, "Client.java", 4, "Cannot resolve request type"
                ),
            ),
        )
        skipped = replace(logical.analysis.results[2], skipped_reason="No baseline supplied")
        analysis = replace(
            logical.analysis,
            results=(logical.analysis.results[0], check, skipped, *logical.analysis.results[3:]),
        )
        pillars[0] = replace(logical, analysis=analysis)
        policy = DecisionPolicy()
        decision = policy.evaluate(pillars)
        self.assertTrue(decision.operational_failure)
        raw = [p.to_dict() for p in pillars]
        with TemporaryDirectory() as temporary:
            for view in ReportView:
                directory = Path(temporary) / view.value
                write_report(pillars, decision, directory, target_name="fixture", view=view)
                saved = json.loads((directory / "report.json").read_text())
                self.assertEqual(saved["reports"], raw)
                self.assertEqual(saved["decision"], decision.to_dict())
                for name in ("report.txt", "summary.md"):
                    output = (directory / name).read_text()
                    self.assertIn("Scanner failed", output)
                    self.assertIn("No baseline supplied", output)
                    self.assertRegex(output, r"Security[\s|]+Unavailable")
                    self.assertIn("Unresolved payload, media or routing evidence", output)
                for pillar in saved["reports"]:
                    if pillar["pillar"] != Pillar.LOGICAL:
                        self.assertIsNone(pillar["metrics"])
        self.assertEqual(policy.evaluate(pillars), decision)

    def test_generic_analysis_notes_are_shortened_without_mutating_original_notes(self):
        notes = (
            "Topology edges express possible dependencies; execution conditions and request-level chains are unknown.",
            "Kafka edges match declared broker/topic bindings; delivery, consumer-group routing and messaging payload compatibility are not inferred.",
            "workflow declaration: .github/workflows/ci.yml:2; source declaration only, runtime behavior unverified.",
            "orders: declared at compose.yaml:4; endpoint correctness and runtime health are unverified.",
            "3 calls could not be mapped to a local service.",
        )
        self.assertEqual(
            concise_notes(notes),
            (
                "Kafka edges match declared broker/topic bindings.",
                "workflow declaration: .github/workflows/ci.yml:2.",
                "orders: declared at compose.yaml:4.",
                notes[-1],
            ),
        )
        analysis = AnalysisReport((ValidationResult(validator_name="Graph", notes=notes),))
        before = asdict(analysis)
        for view in (ReportView.DETAILED, ReportView.DEBUG):
            text = StringIO()
            TextReporter(view=view, width=240).render(analysis, stream=text)
            markdown = MarkdownReporter().render(analysis, view)
            for output in (text.getvalue(), markdown):
                self.assertEqual("execution conditions" in output, view is ReportView.DEBUG)
                self.assertIn("3 calls could not be mapped", output)
        self.assertEqual(asdict(analysis), before)
