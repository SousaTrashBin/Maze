"""Published reports quote configuration lines without their credentials."""

import json
import tempfile
import time
import unittest
from pathlib import Path

from orchestrator.core.results import Severity, Violation
from orchestrator.pipeline.policy import DecisionPolicy
from orchestrator.pipeline.reporting import write_report
from orchestrator.reporting.grouping import ReportView
from orchestrator.reporting.safety import redact
from tests.support.reports import reports


class CredentialRedactionTests(unittest.TestCase):
    def test_masks_square_brackets_in_unquoted_passwords(self):
        for value in ("[secret", "]secret", "before[after]tail", "before]after"):
            with self.subTest(value=value):
                self.assertEqual(
                    redact(f"spring.datasource.password={value}"), "spring.datasource.password=***"
                )

    def test_masks_url_placeholder_defaults_and_preserves_bare_references(self):
        for password in ("${CONFIG}", "${db.password}"):
            with self.subTest(password=password):
                url = f"https://user:{password}@host"
                self.assertEqual(redact(url), url)
        for password in ("${CONFIG:secret}", "${CONFIG:secret@with/slash}"):
            with self.subTest(password=password):
                self.assertEqual(redact(f"https://user:{password}@host"), "https://user:***@host")

    def test_masks_a_secret_key_after_a_backslash(self):
        self.assertEqual(redact(r"dir\password=hunter2"), r"dir\password=***")

    def test_crafted_url_does_not_stall_masking(self):
        started = time.monotonic()
        redact("x://user:" + "${a}" * 5000)
        self.assertLess(time.monotonic() - started, 5)

    def test_masks_credentials_in_json_keys(self):
        masked = redact('{"https://user:s3cr3t@db.internal": {"pool": 5}}')
        self.assertEqual(json.loads(masked), {"https://user:***@db.internal": {"pool": 5}})

    def test_masks_url_passwords_and_secret_values_only(self):
        cases = {
            "url=jdbc:mysql://admin:Sup3r@10.0.0.5:3306/shop": "url=jdbc:mysql://admin:***@10.0.0.5:3306/shop",
            "spring.datasource.password=hunter2": "spring.datasource.password=***",
            "client-secret: abc123": "client-secret: ***",
            'String u = "http://user:pa55@10.0.0.1/api";': 'String u = "http://user:***@10.0.0.1/api";',
            "url=https://user:${PASSWORD}@host": "url=https://user:${PASSWORD}@host",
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

    def test_quoted_secrets_are_masked_in_text_and_valid_json(self):
        line = (
            """password="two words" 'token': 'other words' """
            """{"apiKey":"third value","private-key":42} """
            """secret="${KEEP_ME}" "credentials": "***" """
            r'''password="escaped \" quote"'''
        )
        expected = (
            """password="***" 'token': '***' """
            """{"apiKey":"***","private-key":"***"} """
            """secret="${KEEP_ME}" "credentials": "***" """
            'password="***"'
        )
        self.assertEqual(redact(line), expected)
        self.assertEqual(json.loads(redact(json.dumps({"evidence": line}))), {"evidence": expected})
        self.assertEqual(
            json.loads(redact('{"token": false, "password": "two words"}')),
            {"token": "***", "password": "***"},
        )
        encoded = "evidence=" + json.dumps(line)[1:-1]
        self.assertEqual(redact(encoded), "evidence=" + json.dumps(expected)[1:-1])
        partial = {"evidence": "password=", "next": "unchanged"}
        self.assertEqual(json.loads(redact(json.dumps(partial))), partial)
        finding = Violation(
            severity=Severity.WARNING,
            file="app.yaml",
            line_number=1,
            line_content=line,
            issue="Configuration finding",
        )
        typed = reports(finding=finding)
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            write_report(
                typed,
                DecisionPolicy().evaluate(typed),
                directory,
                target_name="fixture",
                view=ReportView.DETAILED,
            )
            for report in ("report.txt", "summary.md"):
                human = (directory / report).read_text()
                for secret in ("two words", "other words", "third value", "escaped"):
                    self.assertNotIn(secret, human)
            machine = json.loads((directory / "report.json").read_text())
            self.assertIn(
                expected,
                [
                    v["line_content"]
                    for report in machine["reports"]
                    for result in report.get("results", ())
                    for v in result["violations"]
                ],
            )
