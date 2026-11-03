"""One captured model supplies all pillars without source reads or rescanning."""

import asyncio
import hashlib
import os
import shutil
import unittest
from unittest.mock import AsyncMock, patch

from orchestrator.core.analysis.checks import required_check_ids
from orchestrator.core.capture import capture
from orchestrator.core.results import LogicalScope
from orchestrator.core.tooling.semgrep import _scan
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.models import Pillar
from orchestrator.pipeline.policy import DecisionPolicy
from orchestrator.pipeline.reporting import write_report
from tests.support.applications import microservices
from tests.support.environment import require_semgrep, tool_environment
from tests.support.ingestion import captured_model
from tests.support.paths import BASELINE


class PipelineIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_reuses_extraction_and_retains_global_context_without_sources(self):
        require_semgrep()
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            path = target / "payments/src/main/java/InventoryClient.java"
            path.write_text(
                path.read_text().replace('WebClient.create("https://api.example.com");', "")
            )
            proto = (
                'syntax="proto3"; package test; option java_package="test.rpc"; '
                "message Request { string id=1; } message Reply { int32 count=1; } "
                "service Counter { rpc Get (Request) returns (Reply); }"
            )
            for service in ("orders", "payments"):
                (target / service / "counter.proto").write_text(proto)
            captures = []

            def record_capture(root):
                inputs = capture(root)
                captures.append(inputs)
                return inputs

            with (
                patch(
                    "orchestrator.core.tooling.semgrep._scan", new=AsyncMock(wraps=_scan)
                ) as scanner,
                patch("orchestrator.pipeline.ingestion.capture", side_effect=record_capture),
                patch(
                    "orchestrator.core.communication.resilience.projects",
                    side_effect=AssertionError("Normal ingestion acquired deferred resilience"),
                ) as resilience_sources,
            ):
                model = await captured_model(target, BASELINE)
                resilience_sources.assert_not_called()
                self.assertFalse(hasattr(model, "resilience"))
                self.assertEqual(
                    scanner.await_count, 1
                )  # Baseline contracts need no infrastructure scan.
            self.assertEqual(len(captures), 2)
            self.assertEqual(model.source_hashes, captures[0].file_hashes)
            self.assertIsNot(model.source_hashes, captures[0].file_hashes)
            self.assertTrue(model.source_hashes)
            self.assertTrue(
                all(
                    not name.startswith("/") and ".." not in name.split("/")
                    for name in model.source_hashes
                )
            )
            for name, content in captures[0].files.items():
                self.assertEqual(model.source_hashes[name], hashlib.sha256(content).hexdigest())
            self.assertTrue(model.rest.clients)
            self.assertTrue(model.rest.endpoints)
            self.assertEqual(model.edges, (("orders", "payments"), ("payments", "inventory")))
            expected = (
                await analyze(model, Pillar.LOGICAL, include_supporting_checks=True)
            ).to_dict()
            expected_hashes = dict(model.source_hashes)
            document = model.contracts[0]
            document.decode().clear()
            self.assertTrue(document.decode()["paths"])
            shutil.rmtree(target)
            with patch(
                "orchestrator.core.tooling.semgrep._scan",
                new=AsyncMock(side_effect=AssertionError("rescanned")),
            ):
                reports = await asyncio.gather(*(analyze(model, pillar) for pillar in Pillar))
                extended = await analyze(model, Pillar.LOGICAL, include_supporting_checks=True)
                sensitive = await analyze(model, Pillar.LOGICAL, chain_length=2, hub_degree=1)
                relaxed = await analyze(model, Pillar.LOGICAL, chain_length=7, hub_degree=9)
            self.assertEqual(extended.to_dict(), expected)
            output = target.parent / "reports"
            write_report(
                reports, DecisionPolicy().evaluate(reports), output, target_name=model.target_name
            )
            self.assertTrue(
                all(
                    (output / name).is_file()
                    for name in ("report.json", "report.txt", "summary.md")
                )
            )
            self.assertTrue((output / "report.txt").read_text())
            self.assertTrue((output / "summary.md").read_text())
            self.assertEqual(model.source_hashes, expected_hashes)
            with self.assertRaises(TypeError):
                model.source_hashes["forged.java"] = "0" * 64
            for check in ("graph.message_chains", "graph.hublike_dependency"):
                low = next(r for r in sensitive.analysis.results if r.check_id == check)
                high = next(r for r in relaxed.analysis.results if r.check_id == check)
                self.assertTrue(low.violations)
                self.assertFalse(high.violations)
            self.assertEqual(
                {r.check_id for r in reports[0].analysis.results},
                required_check_ids(LogicalScope.MICROSERVICE_CORE),
            )
            self.assertEqual(
                {r.check_id for r in extended.analysis.results},
                required_check_ids(LogicalScope.CORE_AND_SUPPORTING_CHECKS),
            )
            self.assertIsNone(reports[1].to_dict()["metrics"])
            self.assertIsNone(reports[2].to_dict()["metrics"])

    async def test_empty_baseline_is_one_explicit_skip(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            baseline = target.parent / "empty-baseline"
            baseline.mkdir()
            model = await captured_model(target, baseline)
            report = await analyze(model, Pillar.LOGICAL)
            self.assertEqual(len(report.analysis.results), 12)
            diff = next(r for r in report.analysis.results if r.check_id == "contract.openapi_diff")
            self.assertIn("Baseline checkout has no existing OpenAPI specs", diff.skipped_reason)
            self.assertFalse(report.coverage_complete)
