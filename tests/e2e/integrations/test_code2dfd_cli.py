"""The staged and original CLIs expose real Code2DFD extraction and graph feedback."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support.applications import code2dfd_subject as subject
from tests.support.environment import tool_environment
from tests.support.paths import PROJECT_ROOT


class Code2DFDCliTests(unittest.TestCase):
    def test_prepare_consumes_fork_and_analysis_reuses_portable_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "source"
            subject(target)
            context = target / "maze-deployment.json"
            context.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "name": "selected-prod",
                        "sources": ["consumer/pom.xml", "provider/pom.xml"],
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
                        "routes": [],
                    }
                )
            )
            bundle = root / "prepared"
            report = root / "logical"
            commands = (
                (
                    [
                        "-m",
                        "orchestrator.pipeline",
                        "prepare",
                        "--target",
                        str(target),
                        "--code2dfd",
                        "--deployment-context",
                        str(context),
                        "--output",
                        str(bundle),
                    ],
                    0,
                ),
                (
                    [
                        "-m",
                        "orchestrator.pipeline",
                        "analyze",
                        "--target",
                        str(target),
                        "--prepared",
                        str(bundle),
                        "--pillar",
                        "logical",
                        "--output",
                        str(report),
                    ],
                    0,
                ),
                (["main.py", "--target", str(target), "--graph", "--code2dfd", "--no-color"], 0),
            )
            for arguments, expected in commands:
                result = subprocess.run(
                    [sys.executable, *arguments],
                    cwd=PROJECT_ROOT,
                    env=tool_environment(),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                with self.subTest(command=arguments):
                    self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
            facts = json.loads((bundle / "architecture.json").read_text())["architecture"]
            self.assertTrue(facts["revision"])
            self.assertTrue(facts["source_fingerprint"])
            data = json.loads((report / "report.json").read_text())
            self.assertEqual(data["deployment_context_name"], "selected-prod")
            self.assertEqual(data["deployment_context_fingerprint"], facts["context_fingerprint"])
            cycles = next(r for r in data["results"] if r["check_id"] == "graph.cyclic_dependency")
            self.assertTrue(cycles["violations"])
            self.assertTrue(any("Code2DFD" in c["detail"] for c in cycles["coverage"]))
            self.assertFalse(data["coverage_complete"])
