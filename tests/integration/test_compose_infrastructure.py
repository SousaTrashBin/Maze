"""Real-scanner regression for listeners and Compose SQLite identities."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.logical_analysis.infra_analysis.hardcoded_endpoints import (
    HardcodedEndpointsValidator,
)
from orchestrator.logical_analysis.infra_analysis.shared_persistency import (
    SharedPersistencyValidator,
)
from tests.support import require_semgrep, tool_environment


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
