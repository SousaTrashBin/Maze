"""Overview inventory is lossless and keeps evidence/severity boundaries."""

import unittest
from dataclasses import asdict, replace
from io import StringIO

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import AnalysisReport, Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.pipeline.models import Pillar, PillarStatus
from orchestrator.pipeline.policy import DecisionPolicy
from orchestrator.reporting.explanations import explain, review_entities
from orchestrator.reporting.grouping import ReportView, issue_groups, overview_category
from orchestrator.reporting.markdown import MarkdownReporter
from orchestrator.reporting.terminal import TextReporter
from tests.support.reports import reports


def endpoint(line, destination, kind="proven", severity=Severity.WARNING, file="client.java"):
    return Violation(
        severity=severity,
        file=file,
        line_number=line,
        line_content="client.get(url)",
        issue="Destination evidence",
        presentation=FindingPresentation(
            identity=(file, str(line), "1", destination, kind),
            title="Destination evidence",
            category="destination",
            entities=(ReportEntity("Destination", destination),),
        ),
    )


class ActionabilityTests(unittest.TestCase):
    def test_endpoint_guidance_uses_evidence_kind_and_preserves_uncertainty(self):
        for kind, title, review, uncertainty in (
            (
                "proven",
                "Literal address coupling candidate",
                "intentional stable service DNS",
                "intent",
            ),
            (
                "nginx-routing",
                "Routing declaration coupling candidate",
                "proxy route",
                "application call",
            ),
            (
                "kubernetes-environment",
                "Deployment destination coupling candidate",
                "workload",
                "application call",
            ),
            (
                "initializer_candidate",
                "Unproven initializer coupling candidate",
                "Trace assignments",
                "unproven",
            ),
        ):
            with self.subTest(kind=kind):
                finding = replace(
                    endpoint(1, "http://service:80", kind),
                    issue="misleading nginx-routing initializer_candidate words",
                )
                report = AnalysisReport(
                    (
                        ValidationResult(
                            validator_name="Endpoints",
                            check_id=LogicalCheckId.HARDCODED_ENDPOINTS,
                            violations=(finding,),
                        ),
                    )
                )
                for overview in (False, True):
                    explanation = explain(issue_groups(report, overview=overview)[0])
                    self.assertTrue(explanation.title.startswith(title))
                    self.assertIn(review, explanation.review)
                    self.assertIn(uncertainty, explanation.uncertainty)

    def test_endpoint_alternatives_and_unstructured_findings_keep_review_context(self):
        findings = (
            endpoint(1, "http://first:80", "initializer_candidate"),
            endpoint(1, "http://second:80", "initializer_candidate"),
        )
        report = AnalysisReport(
            (
                ValidationResult(
                    validator_name="Endpoints",
                    check_id=LogicalCheckId.HARDCODED_ENDPOINTS,
                    violations=findings,
                ),
            )
        )
        group = issue_groups(report, overview=True)[0]
        explanation = explain(group)
        self.assertIn("http://first:80", explanation.title)
        self.assertIn("http://second:80", explanation.title)
        self.assertIn("all reported alternatives", explanation.review)
        legacy = replace(findings[0], presentation=None, issue="Original raw observation")
        report = replace(report, results=(replace(report.results[0], violations=(legacy,)),))
        explanation = explain(issue_groups(report)[0])
        self.assertIn("coupling candidate", explanation.title)
        self.assertIn("Original raw observation", explanation.title)
        self.assertIn("intentional stable service DNS", explanation.review)

    def test_all_endpoint_views_preserve_raw_findings_groups_and_policy(self):
        for severity in (Severity.WARNING, Severity.ERROR):
            findings = (
                replace(
                    endpoint(1, "http://service:80", severity=severity),
                    rule_id=RuleId.HARDCODED_ENDPOINT,
                ),
                replace(
                    endpoint(2, "http://upstream:80", "nginx-routing", severity),
                    rule_id=RuleId.HARDCODED_ENDPOINT,
                ),
            )
            pillars = []
            for pillar in reports():
                if pillar.pillar is Pillar.LOGICAL:
                    assert pillar.analysis is not None
                    analysis = replace(
                        pillar.analysis,
                        results=tuple(
                            replace(check, violations=findings)
                            if check.check_id == LogicalCheckId.HARDCODED_ENDPOINTS
                            else check
                            for check in pillar.analysis.results
                        ),
                    )
                    pillar = replace(
                        pillar,
                        analysis=analysis,
                        status=(
                            PillarStatus.FAILED
                            if severity is Severity.ERROR
                            else PillarStatus.PASSED
                        ),
                    )
                pillars.append(pillar)
            report = next(p.analysis for p in pillars if p.pillar is Pillar.LOGICAL)
            assert report is not None
            raw = asdict(report)
            decision = DecisionPolicy().evaluate(pillars)
            self.assertEqual(decision.allowed, severity is Severity.WARNING)
            for view in ReportView:
                stream = StringIO()
                TextReporter(view=view, width=180).render(report, stream=stream)
                markdown = MarkdownReporter().render(report, view=view)
                self.assertIn("coupling candidate", stream.getvalue())
                self.assertIn("coupling candidate", markdown)
                self.assertIn("service dns", stream.getvalue().casefold())
                self.assertIn("service dns", markdown.casefold())
                self.assertEqual(asdict(report), raw)
                self.assertEqual(DecisionPolicy().evaluate(pillars), decision)
                self.assertEqual(
                    sum(
                        len(g.findings)
                        for g in issue_groups(report, overview=view is ReportView.OVERVIEW)
                    ),
                    2,
                )

    def test_destination_inventory_groups_sites_without_losing_alternatives(self):
        findings = (
            endpoint(1, "http://a:80"),
            endpoint(1, "http://b:80"),
            endpoint(2, "http://a:80"),
            endpoint(2, "http://b:80"),
            endpoint(3, "http://a:80", "initializer_candidate"),
            endpoint(4, "http://a:80", severity=Severity.ERROR),
            endpoint(1, "http://a:80", file="other.java"),
        )
        report = AnalysisReport(
            (
                ValidationResult(
                    validator_name="Endpoints",
                    violations=findings,
                    check_id=LogicalCheckId.HARDCODED_ENDPOINTS,
                ),
            )
        )
        groups = issue_groups(report, overview=True)
        self.assertEqual(4, len(groups))
        self.assertEqual(7, sum(len(g.findings) for g in groups))
        self.assertEqual(Severity.ERROR, groups[0].severity)
        combined = next(g for g in groups if len(g.findings) == 4)
        self.assertEqual({"http://a:80", "http://b:80"}, {e.value for e in combined.entities})
        entities = {e.label: e.value for e in review_entities(combined, detailed=False)}
        self.assertEqual("4", entities["Raw findings"])
        self.assertEqual("2", entities["Source sites"])
        self.assertEqual("0", entities["Remaining sites"])
        self.assertEqual("Destination inventory", overview_category(combined))
        reversed_report = replace(
            report, results=(replace(report.results[0], violations=tuple(reversed(findings))),)
        )
        self.assertEqual(groups, issue_groups(reversed_report, overview=True))
        self.assertGreater(len(issue_groups(report)), len(groups))
