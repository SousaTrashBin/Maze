"""Recommendations require complete successful runs without observed swapping."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.benchmark_performance import choose_worker, evidence_signature, measure


class PerformanceBenchmarkTests(unittest.TestCase):
    def test_signature_ignores_timings_but_detects_lost_tests(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "tests").mkdir()
            report = root / "tests/integration.json"
            report.write_text(
                json.dumps(
                    {"inventory": ["a", "b"], "successful": True, "seconds": 3, "workers": 1}
                )
            )
            original = evidence_signature(root, "tests")
            report.write_text(
                json.dumps(
                    {"inventory": ["a", "b"], "successful": True, "seconds": 1, "workers": 4}
                )
            )
            self.assertEqual(evidence_signature(root, "tests"), original)
            report.write_text(json.dumps({"inventory": ["a"], "successful": True}))
            self.assertNotEqual(evidence_signature(root, "tests"), original)

    def test_recommendation_rejects_failures_and_prefers_smaller_near_tie(self):
        rows = [
            {"workers": 1, "successful": True, "swap_observed": False, "median_seconds": 20},
            {"workers": 2, "successful": True, "swap_observed": False, "median_seconds": 10.4},
            {"workers": 4, "successful": True, "swap_observed": False, "median_seconds": 10},
            {"workers": 8, "successful": False, "swap_observed": False, "median_seconds": 1},
            {"workers": 16, "successful": True, "swap_observed": True, "median_seconds": 2},
        ]
        self.assertEqual(choose_worker(rows), 2)
        self.assertIsNone(choose_worker(rows[-2:]))

    def test_real_command_failure_remains_a_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            result = measure(
                [sys.executable, "-c", "print('probe'); raise SystemExit(3)"],
                os.environ.copy(),
                Path(directory) / "command.log",
            )
            self.assertEqual(result["returncode"], 3)
            self.assertGreater(result["seconds"], 0)
            self.assertEqual((Path(directory) / "command.log").read_text(), "probe\n")
