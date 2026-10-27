"""Preparation survives job boundaries and analyzers reuse it without rescanning."""

import asyncio
import json
import os
import shutil
import unittest
from unittest.mock import AsyncMock, patch

from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.discovery.services import discover_services
from orchestrator.core.java.models import JavaResponseKind
from orchestrator.core.tooling.semgrep import _scan
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.models import Pillar
from orchestrator.pipeline.policy import DecisionPolicy
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support.applications import microservices
from tests.support.environment import require_semgrep, tool_environment
from tests.support.paths import BASELINE


class PipelineIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_portable_preparation_reuses_scans_and_rejects_changed_source(self) -> None:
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
            with patch(
                "orchestrator.core.tooling.semgrep._scan", new=AsyncMock(wraps=_scan)
            ) as scanner:
                prepared = await prepare(
                    target,
                    BASELINE,
                    ("payments/src/main/java/InventoryClient.java",),
                    extraction_mode=ExtractionMode.NATIVE,
                )
                self.assertEqual(scanner.await_count, 1)
            self.assertEqual(prepared.affected, ("orders", "payments"))
            self.assertEqual([s.name for s in discover_services(target / "orders")], ["."])
            artifact = target.parent / "prepared.json"
            prepared.save(artifact)
            relocated = target.parent / "relocated"
            shutil.copytree(target, relocated)
            restored = PreparedAnalysis.load(artifact, relocated, BASELINE)
            self.assertEqual(restored.model, prepared.model)
            self.assertIs(restored.model.rest.operations[0].response_kind, JavaResponseKind.CALL)
            self.assertTrue(restored.model.rest.clients)
            self.assertTrue(restored.model.rest.endpoints)
            invalid_endpoint = json.loads(artifact.read_text())
            invalid_endpoint["java_endpoints"][0]["service"] = "other"
            invalid_file = target.parent / "invalid-endpoint.json"
            invalid_file.write_text(json.dumps(invalid_endpoint))
            with self.assertRaisesRegex(ValueError, "Java/HTTP provenance"):
                PreparedAnalysis.load(invalid_file, relocated, BASELINE)
            self.assertEqual(
                restored.model.edges, (("orders", "payments"), ("payments", "inventory"))
            )
            document = restored.model.contracts[0]
            altered = document.decode()
            altered.clear()
            self.assertTrue(document.decode()["paths"])
            data = json.loads(artifact.read_text())
            data["calls"][0]["destination"] = "unknown"
            damaged = target.parent / "damaged.json"
            damaged.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "unknown service"):
                PreparedAnalysis.load(damaged, relocated, BASELINE)
            legacy = json.loads(artifact.read_text())
            legacy["schema_version"] = 7
            damaged.write_text(json.dumps(legacy))
            with self.assertRaisesRegex(ValueError, "Unsupported preparation schema"):
                PreparedAnalysis.load(damaged, relocated, BASELINE)
            changed_identity = json.loads(artifact.read_text())
            changed_identity["buf"]["images"][0]["rpc_services"] = ["unrelated.Service"]
            damaged.write_text(json.dumps(changed_identity))
            with self.assertRaisesRegex(ValueError, "RPC identities"):
                PreparedAnalysis.load(damaged, relocated, BASELINE)
            # Legacy cache mutation cannot change the model consumed by analyzers.
            restored.cache.specs.clear()
            restored.cache.graph = None
            restored.cache.maven.clear()
            restored.cache.rest = None
            restored.cache.protobuf = None
            restored.cache.buf = None
            with patch(
                "orchestrator.core.tooling.semgrep._scan",
                new=AsyncMock(side_effect=AssertionError("rescanned")),
            ):
                reports = await asyncio.gather(*(analyze(restored, pillar) for pillar in Pillar))
                extended = await analyze(restored, Pillar.LOGICAL, include_supporting_checks=True)
                sensitive = await analyze(restored, Pillar.LOGICAL, chain_length=2, hub_degree=1)
                relaxed = await analyze(restored, Pillar.LOGICAL, chain_length=7, hub_degree=9)
            for check in ("graph.message_chains", "graph.hublike_dependency"):
                with self.subTest(check=check):
                    low = next(r for r in sensitive.analysis.results if r.check_id == check)
                    high = next(r for r in relaxed.analysis.results if r.check_id == check)
                    self.assertTrue(low.violations)
                    self.assertFalse(high.violations)
            self.assertEqual(sensitive.to_dict()["analysis_settings"]["chain_length"], 2)
            self.assertEqual(relaxed.to_dict()["analysis_settings"]["hub_degree"], 9)
            self.assertEqual(reports[0].to_dict()["logical_scope"], "microservice_core")
            self.assertEqual(extended.to_dict()["logical_scope"], "core_and_supporting_checks")
            default_names = {r["validator_name"] for r in reports[0].to_dict()["results"]}
            extended_names = {r["validator_name"] for r in extended.to_dict()["results"]}
            self.assertIn("REST consumer compatibility", default_names)
            self.assertIn("Contract Analysis: gRPC Compatibility", default_names)
            self.assertIn("Contract Analysis: OpenAPI Contract Diff", default_names)
            self.assertNotIn("Contract Analysis: JSON Body Validation Annotations", default_names)
            self.assertIn("REST consumer compatibility", extended_names)
            self.assertTrue(default_names < extended_names)
            # No usable baseline is one explicit OpenAPI skip, not an extra result.
            empty_baseline = target.parent / "empty-baseline"
            empty_baseline.mkdir()
            empty_prepared = await prepare(
                target, empty_baseline, extraction_mode=ExtractionMode.NATIVE
            )
            empty_report = await analyze(empty_prepared, Pillar.LOGICAL)
            self.assertEqual(len(empty_report.analysis.results), 12)
            skipped_diff = next(
                r for r in empty_report.analysis.results if r.check_id == "contract.openapi_diff"
            )
            self.assertIn(
                "Baseline checkout has no existing OpenAPI specs", skipped_diff.skipped_reason
            )
            self.assertFalse(empty_report.to_dict()["coverage_complete"])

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
