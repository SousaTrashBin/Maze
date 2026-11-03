"""A bounded graph search must not claim that its coverage is complete."""

import unittest
from pathlib import Path
from unittest.mock import patch

import networkx as nx

from orchestrator.core.capabilities import CapabilityStatus, ExtractionCapability
from orchestrator.core.communication import topology
from orchestrator.core.communication.http import RestExtraction
from orchestrator.core.communication.topology import CommunicationKind, ServiceCall
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.services import Service
from orchestrator.logical_analysis.graph.cyclic_dependency import (
    CyclicDependencyValidator,
    cyclic_groups,
)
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

    def graph_model(self):
        gap = CoverageIssue(CoverageReason.DYNAMIC_DESTINATION, "a/Client.java", 3, "Unresolved")
        return application_model(
            services=tuple(Service(name, name) for name in ("a", "b", "isolated")),
            calls=(
                ServiceCall("a", "b", Path("a/Client.java"), 1, "resttemplate"),
                ServiceCall("a", "b", Path("a/Client.java"), 2, "resttemplate"),
                ServiceCall(
                    "b",
                    "a",
                    Path("b/Consumer.java"),
                    1,
                    "kafka-message",
                    CommunicationKind.ASYNCHRONOUS_MESSAGE,
                ),
                ServiceCall("a", None, Path("a/Client.java"), 3, "dynamic"),
            ),
            coverage=(gap, gap),
            topology_failure="Architecture extraction failed; native evidence is partial.",
            rest=RestExtraction(
                (),
                capabilities=tuple(
                    ExtractionCapability(
                        "a", check, "JavaParser", CapabilityStatus.BOUNDED, "Source only"
                    )
                    for check in ("graph.cyclic_dependency", "graph.hublike_dependency")
                ),
            ),
            source_files={
                "a/Client.java": "first call\nsecond call\nunresolved",
                "b/Consumer.java": "message",
            },
        )

    def test_call_graph_preserves_exact_evidence_without_source_access(self):
        model = self.graph_model()
        with (
            patch.object(Path, "read_text", side_effect=AssertionError("source read")),
            patch.object(Path, "read_bytes", side_effect=AssertionError("source read")),
            patch.object(Path, "open", side_effect=AssertionError("source open")),
            patch.object(Path, "exists", side_effect=AssertionError("source lookup")),
            patch.object(Path, "rglob", side_effect=AssertionError("source discovery")),
            patch.object(topology, "extract_topology", side_effect=AssertionError("extraction")),
        ):
            graph = topology.call_graph(model)
        self.assertEqual(set(graph.nodes), {"a", "b", "isolated"})
        self.assertEqual(set(graph.edges), {("a", "b"), ("b", "a")})
        self.assertEqual(
            graph.graph,
            {
                "coverage": model.coverage,
                "failure_reason": model.topology_failure,
                "capabilities": model.rest.capabilities,
                "calls": model.calls,
                "unresolved_calls": (model.calls[-1],),
            },
        )
        self.assertEqual(len(graph.graph["calls"]), 4)
        self.assertEqual(len(graph.graph["coverage"]), 2)

    def test_call_graph_mutation_does_not_change_another_graph_or_model(self):
        model = self.graph_model()
        first, second = topology.call_graph(model), topology.call_graph(model)
        first.remove_node("a")
        first.nodes["b"]["mutated"] = True
        first.graph.clear()
        third = topology.call_graph(model)
        self.assertIsNot(first, second)
        self.assertEqual(set(second.nodes), {"a", "b", "isolated"})
        self.assertEqual(set(second.edges), {("a", "b"), ("b", "a")})
        self.assertEqual(second.nodes["b"], {})
        self.assertTrue(nx.utils.graphs_equal(second, third))
        self.assertEqual(second.graph["calls"], model.calls)
        self.assertEqual(second.graph["coverage"], model.coverage)

    async def test_cycle_uses_canonical_graph_and_retains_partial_call_evidence(self):
        model = self.graph_model()
        with patch(
            "orchestrator.logical_analysis.graph.cyclic_dependency.call_graph",
            wraps=topology.call_graph,
        ) as builder:
            result = await CyclicDependencyValidator().validate(model)
        builder.assert_called_once_with(model)
        self.assertEqual(result.failure_reason, model.topology_failure)
        self.assertEqual(result.coverage, model.coverage)
        self.assertEqual(result.capabilities, (model.rest.capabilities[0],))
        self.assertEqual(len(result.violations), 1)
        self.assertTrue(result.violations[0].presentation.sources)
        self.assertTrue(any("Kafka" in note for note in result.notes))
        self.assertTrue(any("1 extracted call(s)" in note for note in result.notes))
