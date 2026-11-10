"""Overview inventory is lossless and keeps evidence/severity boundaries."""

import unittest
from dataclasses import replace

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import AnalysisReport, Severity, ValidationResult, Violation
from orchestrator.reporting.explanations import review_entities
from orchestrator.reporting.grouping import issue_groups, overview_category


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
