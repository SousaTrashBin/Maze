"""Explicit invocations retain lazy extraction, extension hooks and failure boundaries."""

import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

import networkx as nx

from orchestrator.core.analysis.base_validator import BaseValidator
from orchestrator.core.analysis.cache import CURRENT_EXTRACTION, ExtractionCache, extraction_scope
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.analysis.context_validator import ContextValidator
from orchestrator.core.analysis.runner import run_validators
from orchestrator.core.application import ApplicationModel, MavenModule
from orchestrator.core.communication.http import RestExtraction
from orchestrator.core.contracts.protobuf import ProtoBundle
from orchestrator.core.tooling.semgrep import SemgrepScan
from orchestrator.logical_analysis.graph_analysis.base_graph import GraphAnalysisValidator
from orchestrator.logical_analysis.graph_analysis.message_chains import MessageChainsValidator
from orchestrator.logical_analysis.infra_analysis.hardcoded_endpoints import (
    HardcodedEndpointsValidator,
)


class LegacyValidator(BaseValidator):
    name = "Legacy"
    description = "Path-based extension"

    async def validate(self, target_dir):
        assert CURRENT_EXTRACTION.get().target == target_dir
        return self.result(notes=(str(target_dir),))


class LegacyGraphValidator(GraphAnalysisValidator):
    specificity_name = "Legacy graph"
    description = "Existing graph-base extension"

    async def validate(self, target_dir):
        return self.result(notes=(str(target_dir),))


class FailingValidator(ContextValidator):
    name = "Failure"
    description = "Failure boundary"
    check_id = "test.failure"

    def __init__(self, error):
        self.error = error

    async def validate_context(self, context):
        raise self.error


class CustomChains(MessageChainsValidator):
    @classmethod
    async def get_graph(cls, target_dir):
        return nx.DiGraph((("a", "b"), ("b", "c")))


class AnalysisContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_selected_check_does_not_acquire_unrelated_facts(self):
        context = AnalysisContext(ExtractionCache(Path.cwd()))
        context.cache.scans["infra-rules.yml"] = SemgrepScan(())
        with patch("orchestrator.core.tooling.semgrep._scan", new=AsyncMock()) as scanner:
            report = await run_validators(
                (HardcodedEndpointsValidator(),), context.target, context=context
            )
        scanner.assert_not_awaited()
        self.assertIsNone(report.results[0].failure_reason)
        self.assertIsNone(context.cache.java)
        self.assertIsNone(context.cache.rest)
        self.assertIsNone(context.cache.graph)

    async def test_concurrent_contexts_ignore_foreign_ambient_state(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            contexts = [AnalysisContext(ExtractionCache(root / name)) for name in ("a", "b")]
            scans = [SemgrepScan(()), SemgrepScan(())]
            for context, scan in zip(contexts, scans, strict=True):
                context.cache.scans["infra-rules.yml"] = scan
            foreign = ExtractionCache(root / "foreign")
            with extraction_scope(foreign):
                actual = await asyncio.gather(*(c.scan("infra-rules.yml") for c in contexts))
                self.assertIs(CURRENT_EXTRACTION.get(), foreign)
            for result, expected in zip(actual, scans, strict=True):
                self.assertIs(result, expected)

    async def test_mixed_path_extensions_and_context_checks_keep_order(self):
        context = AnalysisContext(ExtractionCache(Path.cwd()))
        context.cache.scans["infra-rules.yml"] = SemgrepScan(())
        report = await run_validators(
            (LegacyValidator(), HardcodedEndpointsValidator(), LegacyGraphValidator()),
            context.target,
            context=context,
        )
        self.assertEqual(report.results[0].notes, (str(context.target),))
        self.assertEqual(report.results[1].check_id, "infra.hardcoded_endpoints")
        self.assertEqual(report.results[2].notes, (str(context.target),))
        self.assertTrue(all(r.failure_reason is None for r in report.results))
        self.assertIsNone(CURRENT_EXTRACTION.get())

    async def test_overridden_graph_loader_remains_supported(self):
        result = await CustomChains(chain_length=3).validate(Path.cwd())
        self.assertTrue(result.violations)
        self.assertIsNone(result.failure_reason)

    async def test_context_failure_is_incomplete_and_cancellation_propagates(self):
        context = AnalysisContext(ExtractionCache(Path.cwd()))
        report = await run_validators(
            (FailingValidator(ValueError("Unavailable facts")),), context.target, context=context
        )
        self.assertEqual(report.results[0].failure_reason, "ValueError: Unavailable facts")
        self.assertEqual(report.results[0].check_id, "test.failure")
        with self.assertRaises(asyncio.CancelledError):
            await run_validators(
                (FailingValidator(asyncio.CancelledError()),), context.target, context=context
            )

    async def test_context_cannot_supply_facts_for_another_target(self):
        context = AnalysisContext(ExtractionCache(Path.cwd()))
        report = await run_validators(
            (HardcodedEndpointsValidator(),), context.target / "other", context=context
        )
        self.assertEqual(
            report.results[0].failure_reason,
            "ValueError: Analysis context belongs to a different target",
        )

    async def test_model_module_paths_remain_contained(self):
        model = ApplicationModel(
            services=(),
            calls=(),
            contracts=(),
            modules=(MavenModule("../pom.xml", "", "", "jar", (), ()),),
            rest=RestExtraction((), ()),
            protobuf=ProtoBundle((), (), False),
        )
        context = AnalysisContext(ExtractionCache(Path.cwd()), model=model)
        with self.assertRaisesRegex(ValueError, "Artifact path escapes"):
            context.legacy_cache()
