"""An external function contract changes the CLI verdict without creating local edges."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support.applications import code2dfd_subject as subject
from tests.support.environment import tool_environment
from tests.support.paths import PROJECT_ROOT


class ExternalContractCliTests(unittest.TestCase):
    def test_run_checks_external_function_after_gateway_rewrite(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            target = root / "source"
            subject(target)
            (target / "consumer/src/main/resources/application.properties").write_text(
                "peer/mp-rest/url=http://gateway/api/v1/riot\n"
            )
            (target / "consumer/src/main/java/Peer.java").write_text(
                "package example;\nimport jakarta.ws.rs.*;\n"
                "import org.eclipse.microprofile.rest.client.inject.RegisterRestClient;\n"
                '@org.eclipse.microprofile.rest.client.inject.RegisterRestClient(configKey="peer") public interface Peer {\n'
                '@GET @Path("/player/{server}") String good();\n'
                '@GET @Path("/playe/{server}") String bad();\n}\n'
            )
            contract = target / "function-api.json"
            contract.write_text(
                json.dumps(
                    {
                        "openapi": "3.0.3",
                        "info": {"title": "Reviewed function", "version": "1"},
                        "paths": {
                            "/getFilledPlayer/api/v1/riot/player/{server}": {
                                "get": {
                                    "responses": {
                                        "200": {
                                            "description": "OK",
                                            "content": {
                                                "text/plain": {"schema": {"type": "string"}}
                                            },
                                        }
                                    }
                                }
                            }
                        },
                    }
                )
            )
            context = target / "maze-deployment.json"
            context.write_text(
                json.dumps(
                    {
                        "schema_version": 2,
                        "name": "function",
                        "sources": ["consumer/pom.xml"],
                        "services": [
                            {
                                "root": service,
                                "framework": framework,
                                "profile": "prod",
                                "config_files": [
                                    f"{service}/src/main/resources/application.properties"
                                ],
                                "environment": {},
                            }
                            for service, framework in (
                                ("consumer", "quarkus"),
                                ("provider", "spring"),
                            )
                        ],
                        "routes": [
                            {
                                "prefix": "http://gateway/api/v1/riot",
                                "destination": None,
                                "contract": {"file": "function-api.json"},
                                "rewrites": [{"kind": "add_prefix", "value": "/getFilledPlayer"}],
                            }
                        ],
                    }
                )
            )
            output = root / "reports"
            command = [
                sys.executable,
                "-m",
                "orchestrator.pipeline",
                "run",
                "--target",
                str(target),
                "--deployment-context",
                str(context),
                "--output",
                str(output),
            ]
            result = subprocess.run(
                command,
                cwd=PROJECT_ROOT,
                env=tool_environment(),
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            payload = json.loads((output / "report.json").read_text())
            self.assertEqual(payload["policy_mode"], "enforce")
            self.assertTrue(payload["analysis_complete"])
            self.assertFalse(payload["decision"]["allowed"])
            self.assertFalse(payload["decision"]["operational_failure"])
            report = next(report for report in payload["reports"] if report["pillar"] == "logical")
            rest = next(
                r for r in report["results"] if r["check_id"] == "contract.rest_compatibility"
            )
            self.assertEqual(len(rest["violations"]), 1)
            self.assertIn(
                "/getFilledPlayer/api/v1/riot/playe/{server}", rest["violations"][0]["issue"]
            )
            self.assertIn("function-api.json", str(rest["violations"][0]))
            self.assertFalse((output / "prepared").exists())
            self.assertNotIn("maze-captured-", json.dumps(report))
            report_output = root / "report-mode"
            report_command = [*command[:-1], str(report_output), "--policy-mode", "report"]
            relaxed = subprocess.run(
                report_command,
                cwd=PROJECT_ROOT,
                env=tool_environment(),
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(relaxed.returncode, 0, relaxed.stdout + relaxed.stderr)
            retained = json.loads((report_output / "report.json").read_text())
            self.assertEqual(retained["reports"], payload["reports"])
            self.assertEqual(retained["decision"], payload["decision"])
            self.assertEqual(retained["policy_mode"], "report")
            unbound_context = json.loads(context.read_text())
            del unbound_context["routes"][0]["contract"]
            context.write_text(json.dumps(unbound_context))
            unbound_output = root / "unbound"
            command[-1] = str(unbound_output)
            result = subprocess.run(
                command,
                cwd=PROJECT_ROOT,
                env=tool_environment(),
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            report = next(
                report
                for report in json.loads((unbound_output / "report.json").read_text())["reports"]
                if report["pillar"] == "logical"
            )
            rest = next(
                r for r in report["results"] if r["check_id"] == "contract.rest_compatibility"
            )
            self.assertFalse(rest["violations"])
            self.assertFalse(report["coverage_complete"])
            self.assertTrue(
                any(
                    "no reviewed provider contract binding" in c["detail"]
                    and c["reason"] == "MISSING_CONTRACT"
                    for c in rest["coverage"]
                )
            )
            strict_output = root / "strict"
            strict_command = [*command[:-1], str(strict_output), "--require-complete-coverage"]
            strict = subprocess.run(
                strict_command,
                cwd=PROJECT_ROOT,
                env=tool_environment(),
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(strict.returncode, 1, strict.stdout + strict.stderr)
            rejected = json.loads((strict_output / "report.json").read_text())
            self.assertTrue(rejected["analysis_complete"])
            self.assertFalse(rejected["coverage_complete"])
            self.assertFalse(rejected["decision"]["allowed"])
            self.assertFalse(rejected["decision"]["operational_failure"])
            self.assertTrue(
                any("coverage" in reason.lower() for reason in rejected["decision"]["reasons"])
            )
            strict_report = next(row for row in rejected["reports"] if row["pillar"] == "logical")
            self.assertEqual(strict_report, report)
