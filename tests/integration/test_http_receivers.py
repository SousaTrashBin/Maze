"""Receiver evidence prevents local helpers and shadowing from inventing HTTP calls."""

import os
import unittest
from unittest.mock import patch

from orchestrator.logical_analysis.graph_analysis.base_graph import GraphAnalysisValidator
from tests.support import microservices, tool_environment


class HttpReceiverTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_api_rebuilds_after_source_edits_in_same_event_loop(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            first = await GraphAnalysisValidator.get_graph(target)
            self.assertNotIn(("inventory", "orders"), first.edges)
            (target / "inventory/src/main/java/NewClient.java").write_text(
                '@FeignClient(name="orders") interface NewClient {}'
            )
            second = await GraphAnalysisValidator.get_graph(target)
            self.assertIsNot(first, second)
            self.assertIn(("inventory", "orders"), second.edges)
