"""Real-scanner regression for listeners and Compose SQLite identities."""

import os
import shutil
import tempfile
import unittest
from dataclasses import replace
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.results import AnalysisReport, ValidationResult
from orchestrator.logical_analysis.infrastructure.hardcoded_endpoints import (
    HardcodedEndpointsValidator,
)
from orchestrator.logical_analysis.infrastructure.shared_persistency import (
    SharedPersistencyValidator,
)
from orchestrator.reporting.terminal import TextReporter
from tests.support.environment import require_semgrep, tool_environment


class ComposeInfrastructureTests(unittest.IsolatedAsyncioTestCase):
    async def test_listener_exclusions_and_shared_sqlite_mounts(self) -> None:
        require_semgrep()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory)
            for name in ("training", "analysis"):
                (root / name).mkdir()
                (root / name / "build.gradle").write_text("// Static marker\n")
            (root / "control.yaml").write_text(
                "hosts: localhost\nendpoint: http://localhost:9000\n"
            )
            compose = root / "compose.yaml"
            compose.write_text("""services:
  training:
    build: ./training
    command: uvicorn main:app --host 0.0.0.0 --port 8000
    environment:
      PLATFORM_DB: /data/platform.db
    volumes: ["./shared:/data"]
  analysis:
    build: ./analysis
    command: uvicorn main:app --host=0.0.0.0 --port 8001
    environment: ["PLATFORM_DB=/data/platform.db"]
    volumes:
      - type: bind
        source: ./shared
        target: /data
""")
            endpoints = await HardcodedEndpointsValidator().validate(root)
            self.assertEqual(len(endpoints.violations), 1)
            self.assertEqual(endpoints.violations[0].line_number, 2)
            shared = await SharedPersistencyValidator().validate(root)
            self.assertEqual(len(shared.warnings), 1)
            self.assertIn("analysis, training", shared.warnings[0].line_content)
            self.assertNotIn(str(root), shared.warnings[0].issue)
            presentation = shared.warnings[0].presentation
            assert presentation is not None
            self.assertEqual({s.line for s in presentation.sources}, {6, 7, 11, 13})
            self.assertEqual({s.label for s in presentation.sources}, {"analysis", "training"})
            self.assertIn("PLATFORM_DB: /data/platform.db", presentation.sources[0].content)
            output = StringIO()
            TextReporter().render(AnalysisReport((shared,)), stream=output)
            self.assertIn("╭─ compose.yaml:6 · training", output.getvalue())
            self.assertIn("11 │", output.getvalue())
            self.assertNotIn("G001", output.getvalue())
            self.assertNotIn("Captured context", output.getvalue())
            with tempfile.TemporaryDirectory() as elsewhere:
                relocated = Path(elsewhere) / "copy"
                shutil.copytree(root, relocated)
                copied = await SharedPersistencyValidator().validate(relocated)
                self.assertEqual(copied.warnings[0].issue, shared.warnings[0].issue)
            compose.write_text(
                compose.read_text().replace("source: ./shared", "source: ./different")
            )
            isolated = await SharedPersistencyValidator().validate(root)
            self.assertEqual(isolated.violations, ())

    async def test_connection_excerpts_redact_credentials_without_changing_findings(self) -> None:
        require_semgrep()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory)
            for name in ("consumer", "producer"):
                (root / name).mkdir()
                (root / name / "build.gradle").write_text("// Static service marker\n")
                (root / name / "application.properties").write_text(
                    "spring.datasource.url=jdbc:postgresql://alice:secret@data:5432/orders\n"
                )
            result = await SharedPersistencyValidator().validate(root)
            self.assertEqual(len(result.warnings), 1)
            presentation = result.warnings[0].presentation
            assert presentation is not None
            self.assertEqual(len(presentation.sources), 2)
            self.assertNotIn("alice", str(result.to_dict()))
            self.assertNotIn("secret", str(result.to_dict()))
            self.assertTrue(all("credentials redacted" in s.label for s in presentation.sources))
            output = StringIO()
            TextReporter().render(AnalysisReport((result,)), stream=output)
            self.assertIn("application.properties:1", output.getvalue())
            self.assertNotIn("secret", output.getvalue())
            bare = ValidationResult(
                validator_name=result.validator_name,
                check_id=result.check_id,
                violations=tuple(replace(f, presentation=None) for f in result.violations),
                coverage=result.coverage,
            )
            self.assertEqual(result.violations, bare.violations)
            self.assertEqual(AnalysisReport((result,)).exit_code, AnalysisReport((bare,)).exit_code)
