"""Published reports quote configuration lines without their credentials."""

import tempfile
import unittest
from pathlib import Path

from orchestrator.core.results import Severity, Violation
from orchestrator.pipeline.policy import DecisionPolicy
from orchestrator.pipeline.reporting import write_report
from orchestrator.reporting.grouping import ReportView
from orchestrator.reporting.safety import redact
from tests.support.reports import reports


class CredentialRedactionTests(unittest.TestCase):
    def test_masks_url_passwords_and_secret_values_only(self):
        cases = {
            "url=jdbc:mysql://admin:Sup3r@10.0.0.5:3306/shop": "url=jdbc:mysql://admin:***@10.0.0.5:3306/shop",
            "spring.datasource.password=hunter2": "spring.datasource.password=***",
            "client-secret: abc123": "client-secret: ***",
            'String u = "http://user:pa55@10.0.0.1/api";': 'String u = "http://user:***@10.0.0.1/api";',
            "password=${DB_PASSWORD}": "password=${DB_PASSWORD}",
            "token-uri: http://localhost:9000/oauth/token": "token-uri: http://localhost:9000/oauth/token",
            "orders.url=http://localhost:8080/orders": "orders.url=http://localhost:8080/orders",
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                self.assertEqual(redact(line), expected)

    def test_report_files_do_not_contain_the_matched_line_credentials(self):
        line = "spring.datasource.url=jdbc:mysql://admin:Sup3rS3cret@10.0.0.5:3306/shop"
        finding = Violation(
            severity=Severity.WARNING,
            file="shop/src/main/resources/application.properties",
            line_number=2,
            line_content=line,
            issue="Hardcoded IP/localhost in properties/env file.",
        )
        typed = reports(finding=finding)
        decision = DecisionPolicy().evaluate(typed)
        with tempfile.TemporaryDirectory() as temporary:
            for view in ReportView:
                directory = Path(temporary) / view.value
                write_report(typed, decision, directory, target_name="shop", view=view)
                for name in ("report.json", "report.txt", "summary.md"):
                    with self.subTest(view=view, file=name):
                        text = (directory / name).read_text()
                        self.assertNotIn("Sup3rS3cret", text)
                self.assertIn("admin:***@10.0.0.5", (directory / "report.json").read_text())
