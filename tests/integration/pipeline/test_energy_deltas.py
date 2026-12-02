"""The energy pillar reports exactly the per-request work a change adds, from captured source."""

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.results import Severity
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.models import Pillar, PillarStatus
from orchestrator.pipeline.policy import DecisionPolicy
from tests.support.environment import tool_environment
from tests.support.ingestion import captured_model

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures/energy"


class EnergyDeltaPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_repeated_remote_call_and_added_repository_call_are_the_only_deltas(self):
        # The consumer workflow scans this same baseline and candidate.
        with patch.dict(os.environ, tool_environment()):
            model = await captured_model(FIXTURES / "candidate", FIXTURES / "baseline")
            report = await analyze(model, Pillar.ENERGY)
        assert report.analysis is not None
        (result,) = report.analysis.results
        self.assertEqual(result.coverage, ())
        self.assertIs(report.status, PillarStatus.PASSED)
        deltas = {
            v.presentation.identity: {e.label: e.value for e in v.presentation.entities[2:]}
            for v in result.violations
            if v.presentation is not None
        }
        self.assertEqual(
            deltas,
            {
                ("orders", "GET", "/orders", "orders"): {"statements": "+2"},
                ("orders", "GET", "/orders", "stock"): {
                    "requests GET /stock/items": "+1",
                    "data accesses": "+3",
                    "statements": "+3",
                },
                ("stock", "GET", "/stock/items", "stock"): {
                    "data accesses": "+1",
                    "statements": "+1",
                },
            },
        )
        self.assertEqual({v.severity for v in result.violations}, {Severity.WARNING})
        self.assertIsNone(report.to_dict()["metrics"])
        logical = await analyze(model, Pillar.LOGICAL)
        security = await analyze(model, Pillar.SECURITY)
        decision = DecisionPolicy().evaluate((logical, security, report))
        self.assertNotIn("energy", " ".join(decision.reasons))
