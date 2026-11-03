"""Real analyzers run isolated, hand-labeled Spring/Quarkus source fragments."""

import os
import unittest
from unittest.mock import patch

from orchestrator.evaluation.static.engine import evaluate
from tests.support.environment import require_semgrep, tool_environment
from tests.support.paths import PROJECT_ROOT


class LabeledCrossServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_benchmark_warning_controls_match_independent_roles(self):
        require_semgrep()
        with patch.dict(os.environ, tool_environment()):
            report = await evaluate(
                PROJECT_ROOT / "tests/fixtures/labeled/benchmark-regressions/manifest.json"
            )
        self.assertEqual(report["counts"]["true_positive"], 1)
        for key in ("false_positive", "false_negative", "incomplete_cases", "unevaluated_cases"):
            self.assertEqual(report["counts"][key], 0)
        self.assertEqual(report["counts"]["true_negative_cases"], 3)

    async def test_cross_service_findings_and_known_coverage_match_labels(self) -> None:
        require_semgrep()
        with patch.dict(os.environ, tool_environment()):
            report = await evaluate(
                PROJECT_ROOT / "tests/fixtures/labeled/cross-service/manifest.json"
            )
        self.assertEqual(len(report["cases"]), 18)
        self.assertEqual(
            report["counts"],
            {
                "true_positive": 8,
                "false_positive": 0,
                "false_negative": 0,
                "true_negative_cases": 3,
                "unevaluated_cases": 11,
                "incomplete_cases": 0,
                "unexpected_coverage": 0,
                "missing_coverage": 0,
            },
        )
        self.assertIsNone(report["precision"])
        self.assertIsNone(report["recall"])
        for case in report["cases"]:
            self.assertEqual(len(case["source_fingerprint"]), 64)
            self.assertTrue(case["rationale"])
            self.assertGreaterEqual(case["elapsed_seconds"], 0)
            for finding in case["actual_findings"]:
                self.assertNotIn("maze-evaluation-", finding["file"])
        # This database case exercises real Semgrep despite the corpus's tests/ path.
        database = next(c for c in report["cases"] if c["id"] == "database-shared")
        self.assertEqual(database["counts"]["true_positive"], 1)
