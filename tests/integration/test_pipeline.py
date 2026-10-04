"""Preparation survives job boundaries and analyzers reuse it without rescanning."""

import asyncio
import os
import shutil
import unittest
from unittest.mock import AsyncMock, patch

from orchestrator.core.scanner import _scan
from orchestrator.core.services import discover_services
from orchestrator.pipeline import DecisionPolicy, Pillar, PreparedAnalysis, analyze, prepare
from tests.support import BASELINE, microservices, require_semgrep, tool_environment


class PipelineIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_portable_preparation_reuses_scans_and_rejects_changed_source(self) -> None:
        require_semgrep()
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            path = target / "payments/src/main/java/InventoryClient.java"
            path.write_text(
                path.read_text().replace('WebClient.create("https://api.example.com");', "")
            )
            with patch("orchestrator.core.scanner._scan", new=AsyncMock(wraps=_scan)) as scanner:
                prepared = await prepare(
                    target, BASELINE, ("payments/src/main/java/InventoryClient.java",)
                )
                self.assertEqual(scanner.await_count, 6)
            self.assertEqual(prepared.affected, ("orders", "payments"))
            self.assertEqual([s.name for s in discover_services(target / "orders")], ["."])
            artifact = target.parent / "prepared.json"
            prepared.save(artifact)
            relocated = target.parent / "relocated"
            shutil.copytree(target, relocated)
            restored = PreparedAnalysis.load(artifact, relocated, BASELINE)
            with patch(
                "orchestrator.core.scanner._scan",
                new=AsyncMock(side_effect=AssertionError("rescanned")),
            ):
                reports = await asyncio.gather(*(analyze(restored, pillar) for pillar in Pillar))
            self.assertTrue(
                DecisionPolicy()
                .evaluate([r.to_dict() for r in reports], {"local": "local"})
                .allowed
            )
            self.assertIsNone(reports[1].to_dict()["metrics"])
            (relocated / "orders/src/main/java/PaymentsClient.java").write_text("changed")
            with self.assertRaisesRegex(ValueError, "source changed"):
                PreparedAnalysis.load(artifact, relocated, BASELINE)
            with self.assertRaisesRegex(ValueError, "same baseline"):
                PreparedAnalysis.load(artifact, target)
