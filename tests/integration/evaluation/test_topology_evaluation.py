"""The fixed source stack retains independently labeled topology recovery."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.evaluation.static.engine import evaluate
from tests.support.environment import tool_environment
from tests.support.paths import PROJECT_ROOT


class TopologyEvaluationTests(unittest.IsolatedAsyncioTestCase):
    async def test_lookalikes_do_not_create_edges_or_cycles(self):
        corpus = PROJECT_ROOT / "tests/fixtures/labeled/topology"
        labels = json.loads((corpus / "manifest.json").read_text())
        cases = [case for case in labels["cases"] if case["id"].endswith("lookalike")]
        self.assertEqual(len(cases), 4)
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory)
            for case in cases:
                shutil.copytree(corpus / case["target"], root / case["target"])
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps(labels | {"cases": cases}))
            result = await evaluate(manifest)
        for row in result["cases"]:
            self.assertIsNone(row["failure_reason"], row)
            topology = row["topology"]
            self.assertEqual(topology["edges"], [{"source": "b", "destination": "a"}])
            self.assertEqual(topology["counts"]["extra_edges"], 0)
            self.assertEqual(topology["counts"]["missed_edges"], 0)
            self.assertEqual(topology["cycles"], [])
            self.assertNotIn("maze-input", json.dumps(topology))
