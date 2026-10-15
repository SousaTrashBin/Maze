"""An external function contract changes the CLI verdict without creating local edges."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from orchestrator.pipeline.preparation.models import PreparedAnalysis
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
                "--code2dfd",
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
            report = json.loads((output / "logical/report.json").read_text())
            rest = next(
                r for r in report["results"] if r["check_id"] == "contract.rest_compatibility"
            )
            self.assertEqual(len(rest["violations"]), 1)
            self.assertIn(
                "/getFilledPlayer/api/v1/riot/playe/{server}", rest["violations"][0]["issue"]
            )
            self.assertIn("function-api.json", str(rest["violations"][0]))
            http = json.loads((output / "prepared/http.json").read_text())
            consumer = [op for op in http["rest_operations"] if op["source"] == "consumer"]
            self.assertTrue(all(op["destination"] is None for op in consumer))
            self.assertTrue(
                all(op["contract_owner"] == "external:function-api.json" for op in consumer)
            )
            self.assertNotIn("http://gateway", json.dumps(http))
            loaded = PreparedAnalysis.load(output / "prepared", target)
            self.assertIn("external:function-api.json", {c.service for c in loaded.model.contracts})
            contract.write_text(contract.read_text().replace("/player/", "/changed/"))
            with self.assertRaisesRegex(ValueError, "deployment context changed"):
                PreparedAnalysis.load(output / "prepared", target)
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
            report = json.loads((unbound_output / "logical/report.json").read_text())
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
