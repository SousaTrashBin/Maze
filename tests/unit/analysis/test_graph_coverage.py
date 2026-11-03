"""A bounded graph search must not claim that its coverage is complete."""

import unittest
from pathlib import Path
from unittest.mock import patch

import networkx as nx

from orchestrator.core.communication.topology import ServiceCall
from orchestrator.core.coverage import CoverageReason
from orchestrator.core.discovery.services import Service
from orchestrator.logical_analysis.graph.cyclic_dependency import cyclic_groups
from orchestrator.logical_analysis.graph.message_chains import MessageChainsValidator
from tests.support.models import application_model


class GraphCoverageTests(unittest.IsolatedAsyncioTestCase):
    async def test_chain_search_cap_retains_coverage_gap(self):
        graph = nx.DiGraph([("orders", "payments"), ("payments", "inventory")])
        validator = MessageChainsValidator(chain_length=2)
        validator.MAX_FINDINGS = 1
        model = application_model(
            services=tuple(Service(name, name) for name in graph.nodes),
            calls=tuple(
                ServiceCall(a, b, Path(f"{a}/Client.java"), 1, "test") for a, b in graph.edges
            ),
        )
        result = await validator.validate(model)
        self.assertTrue(result.violations)
        self.assertEqual(len(result.coverage), 1)
        self.assertIs(result.coverage[0].reason, CoverageReason.UNSUPPORTED)
        self.assertIn("budget", result.coverage[0].detail)

    def test_cyclic_groups_cover_each_cyclic_component_deterministically(self):
        edges = [("a", "b"), ("b", "c"), ("c", "a"), ("a", "c"), ("x", "x"), ("c", "d")]
        graph = nx.DiGraph(edges)
        witnesses = cyclic_groups(graph)
        self.assertEqual(len(witnesses), 2)
        self.assertEqual(cyclic_groups(nx.DiGraph(reversed(edges))), witnesses)
        for group in witnesses:
            cycle = group.witness
            for source, destination in zip(cycle, (*cycle[1:], cycle[0]), strict=True):
                self.assertTrue(graph.has_edge(source, destination))
        self.assertEqual(witnesses[0].services, ("a", "b", "c"))
        self.assertEqual(witnesses[1].witness, ("x",))
        self.assertFalse(cyclic_groups(nx.DiGraph([("a", "b"), ("b", "c")])))

    def test_dense_component_has_one_witness_without_cycle_enumeration(self):
        graph = nx.complete_graph([f"service_{n}" for n in range(70)], create_using=nx.DiGraph)
        with patch("networkx.simple_cycles", side_effect=AssertionError("Exhaustive search")):
            witnesses = cyclic_groups(graph)
        self.assertEqual(len(witnesses), 1)
        self.assertEqual(len(witnesses[0].services), 70)
        self.assertGreaterEqual(len(witnesses[0].witness), 2)
