"""A bounded graph search must not claim that its coverage is complete."""

import unittest
from pathlib import Path
from unittest.mock import patch

import networkx as nx

from orchestrator.core.capabilities import CapabilityStatus, ExtractionCapability
from orchestrator.core.communication import topology
from orchestrator.core.communication.http import RestExtraction
from orchestrator.core.communication.topology import CallOrigin, CommunicationKind, ServiceCall
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.services import Service
from orchestrator.logical_analysis.graph.cyclic_dependency import (
    CyclicDependencyValidator,
    cyclic_groups,
)
from orchestrator.logical_analysis.graph.hublike_dependency import HublikeDependencyValidator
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

    async def test_chain_witness_is_reused_across_overlapping_paths(self):
        model = application_model(
            services=tuple(Service(name, name) for name in ("a", "b", "c", "d")),
            calls=tuple(
                ServiceCall(src, dst, Path("Client.java"), line, "resttemplate")
                for line, (src, dst) in enumerate((("a", "b"), ("b", "c"), ("b", "d")), 1)
            ),
            source_files={"Client.java": "one\ntwo\nthree"},
        )
        result = await MessageChainsValidator(chain_length=3).validate(model)
        self.assertEqual(len(result.violations), 2)
        left, right = (v.presentation for v in result.violations)
        self.assertIs(left.sources[0], right.sources[0])
        self.assertEqual({left.sources[1].highlight_line, right.sources[1].highlight_line}, {2, 3})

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

    async def test_chain_and_hub_show_parallel_call_sources_kinds_and_missing_evidence(self):
        from dataclasses import replace

        from orchestrator.core.results import AnalysisReport
        from orchestrator.reporting.grouping import ReportView
        from orchestrator.reporting.markdown import MarkdownReporter

        model = self.graph_model()
        parallel = ServiceCall(
            "a",
            "b",
            Path("a/Other.java"),
            1,
            "webclient",
            CommunicationKind.REACTIVE_HTTP,
            origin=CallOrigin.CODE2DFD,
        )
        missing = ServiceCall("b", "c", Path("b/Missing.java"), 7, "test")
        model = replace(
            model,
            services=(*model.services, Service("c", "c")),
            calls=(*model.calls, parallel, parallel, missing),
            source_files={**model.source_files, "a/Other.java": "reactive call"},
        )
        for validator in (MessageChainsValidator(3), HublikeDependencyValidator(1)):
            with (
                patch.object(Path, "open", side_effect=AssertionError("No source reopening")),
                patch.object(Path, "read_text", side_effect=AssertionError("No source reopening")),
            ):
                result = await validator.validate(model)
            self.assertEqual(result.failure_reason, model.topology_failure)
            self.assertEqual(result.coverage, model.coverage)
            self.assertTrue(any("could not be mapped" in note for note in result.notes))
            sources = [source for v in result.violations for source in v.presentation.sources]
            self.assertTrue(any(source.file == "a/Other.java" for source in sources))
            self.assertTrue(all("unresolved" not in source.label for source in sources))
            for finding in result.violations:
                self.assertEqual(
                    len(finding.presentation.sources), len(set(finding.presentation.sources))
                )
            entities = [e for v in result.violations for e in v.presentation.entities]
            self.assertTrue(
                any(e.label == "Source unavailable" and "b → c" in e.value for e in entities)
            )
            rendered = MarkdownReporter().render(AnalysisReport((result,)), ReportView.DETAILED)
            self.assertIn("REACTIVE_HTTP", rendered)
            self.assertIn("code2dfd", rendered)
            if isinstance(validator, HublikeDependencyValidator):
                self.assertIn("ASYNCHRONOUS_MESSAGE", rendered)
                self.assertEqual(len(result.violations), 5)
                self.assertEqual(
                    {v.presentation.identity for v in result.violations},
                    {
                        ("a", "incoming"),
                        ("a", "outgoing"),
                        ("b", "incoming"),
                        ("b", "outgoing"),
                        ("c", "incoming"),
                    },
                )
            else:
                self.assertEqual(len(result.violations), 1)
                self.assertEqual(result.violations[0].presentation.identity, ("a", "b", "c"))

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
