"""A bounded graph search must not claim that its coverage is complete."""

import unittest
from unittest.mock import AsyncMock, patch

import networkx as nx

from orchestrator.core.coverage import CoverageReason
from orchestrator.logical_analysis.graph_analysis.message_chains import MessageChainsValidator


class GraphCoverageTests(unittest.IsolatedAsyncioTestCase):
    async def test_chain_search_cap_retains_coverage_gap(self):
        graph = nx.DiGraph([("orders", "payments"), ("payments", "inventory")])
        validator = MessageChainsValidator(chain_length=2)
        validator.MAX_FINDINGS = 1
        with patch.object(validator, "get_graph", new=AsyncMock(return_value=graph)):
            result = await validator.validate(".")
        self.assertTrue(result.violations)
        self.assertEqual(len(result.coverage), 1)
        self.assertIs(result.coverage[0].reason, CoverageReason.UNSUPPORTED)
        self.assertIn("budget", result.coverage[0].detail)
