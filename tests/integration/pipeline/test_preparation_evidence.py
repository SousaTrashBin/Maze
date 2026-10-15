"""Graph and baseline evidence must survive extraction, job boundaries and changes."""

import json
import os
import shutil
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import yaml

from orchestrator.core.analysis.cache import ExtractionCache, extraction_scope
from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.analysis.settings import LogicalAnalysisSettings
from orchestrator.core.contracts.buf import compare_buf
from orchestrator.core.results import AnalysisReport, LogicalScope
from orchestrator.logical_analysis.contracts.openapi_diff import OpenApiDiffValidator
from orchestrator.logical_analysis.graph.cyclic_dependency import CyclicDependencyValidator
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.models import Pillar
from orchestrator.pipeline.policy import DecisionPolicy
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.identity import fingerprint, rules_fingerprint
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support.applications import microservices
from tests.support.environment import tool_environment
from tests.support.paths import BASELINE, PROJECT_ROOT


class PreparationEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_rpc_method_removal_survives_prepared_reload(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            baseline = target.parent / "rpc-baseline"
            source = """syntax="proto3"; package shop;
message Request {} message Reply {}
service Shop { rpc Kept(Request) returns(Reply); rpc Removed(Request) returns(Reply); }
"""
            (target / "orders/shop.proto").write_text(source)
            shutil.copytree(target, baseline)
            (target / "orders/shop.proto").write_text(
                source.replace("rpc Removed(Request) returns(Reply);", "")
            )
            before = fingerprint(target)
            prepared = await prepare(target, baseline)
            bundle = target.parent / "rpc-prepared"
            prepared.save(bundle)
            loaded = PreparedAnalysis.load(bundle, target, baseline)
            findings, _, _ = await compare_buf(loaded.model.buf)
            self.assertEqual(
                [f.rule_id for f in findings if f.rule_id == "maze:grpc-method-retained"],
                ["maze:grpc-method-retained"],
            )
            self.assertEqual(fingerprint(target), before)

    async def test_exchange_preserves_cycles_consumers_and_dynamic_fallback(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            for path in target.rglob("*.java"):
                path.unlink()
            client = target / "orders/src/main/java/ExchangeClient.java"
            client.write_text(
                'class ExchangeClient { org.springframework.web.client.RestTemplate rest; void call() { rest.exchange("http://payments/items", HttpMethod.GET, null, Integer.class); } }'
            )
            (target / "payments/src/main/java/ReturnClient.java").write_text(
                '@org.springframework.cloud.openfeign.FeignClient(name="orders") interface ReturnClient {}'
            )
            changes = ("payments/src/main/java/ReturnClient.java",)
            prepared = await prepare(target, changes=changes)
            self.assertEqual(prepared.affected, ("orders", "payments"))
            call = next(call for call in prepared.model.calls if call.check_id == "rest-exchange")
            self.assertEqual(
                (call.source, call.destination, call.file.name, call.line),
                ("orders", "payments", "ExchangeClient.java", 1),
            )
            self.assertTrue(any("exchange" in c.detail for c in prepared.model.rest.coverage))
            artifact = target.parent / "exchange.json"
            prepared.save(artifact)
            restored = PreparedAnalysis.load(artifact, target)
            self.assertEqual(restored.model, prepared.model)
            with extraction_scope(restored.validator_cache()):
                result = await CyclicDependencyValidator().validate(target)
            self.assertTrue(any("Cyclic service dependency" in v.issue for v in result.violations))
            client.write_text(client.read_text().replace('"http://payments/items"', "ENDPOINT"))
            unresolved = await prepare(target, changes=changes)
            self.assertEqual(unresolved.affected, ("inventory", "orders", "payments"))
            self.assertTrue(
                any(
                    c.check_id == "rest-exchange" and c.destination is None
                    for c in unresolved.model.calls
                )
            )

    async def test_baseline_ownership_gaps_survive_reload_and_strict_policy(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            baseline = target.parent / "baseline"
            shutil.copytree(BASELINE, baseline)
            document = yaml.safe_load((baseline / "orders/openapi.yaml").read_text())
            (baseline / "unknown-service-openapi.json").write_text(json.dumps(document))
            with extraction_scope(ExtractionCache(target, extraction_mode=ExtractionMode.NATIVE)):
                direct = await OpenApiDiffValidator(baseline).validate(target)
            self.assertFalse(direct.violations)
            self.assertEqual(len(direct.coverage), 1)
            self.assertEqual(direct.coverage[0].file, "unknown-service-openapi.json")
            self.assertIn("Baseline contract", direct.coverage[0].detail)
            prepared = await prepare(target, baseline, extraction_mode=ExtractionMode.NATIVE)
            self.assertEqual(len(prepared.model.baseline_contract_coverage), 1)
            artifact = target.parent / "baseline.json"
            prepared.save(artifact)
            restored = PreparedAnalysis.load(artifact, target, baseline)
            self.assertEqual(
                restored.model.baseline_contract_coverage, prepared.model.baseline_contract_coverage
            )
            reports = [
                await analyze(restored, pillar, include_supporting_checks=True) for pillar in Pillar
            ]
            logical = reports[0]
            diff = next(
                result
                for result in logical.analysis.results
                if result.validator_name == direct.validator_name
            )
            self.assertEqual(diff.coverage, direct.coverage)
            # Isolate ownership coverage so rejection cannot be caused by other gaps.
            clean_results = tuple(
                result
                if result.check_id == diff.check_id
                else replace(
                    result, violations=(), coverage=(), skipped_reason=None, failure_reason=None
                )
                for result in logical.analysis.results
            )
            reports[0] = replace(
                logical, analysis=AnalysisReport(clean_results, logical.analysis.scope)
            )
            serialized = [report.to_dict() for report in reports]
            self.assertTrue(
                DecisionPolicy(
                    expected_settings=LogicalAnalysisSettings(
                        scope=LogicalScope.CORE_AND_SUPPORTING_CHECKS
                    )
                )
                .evaluate(serialized, {"local": "local"})
                .allowed
            )
            self.assertFalse(
                DecisionPolicy(
                    require_complete_coverage=True,
                    expected_settings=LogicalAnalysisSettings(
                        scope=LogicalScope.CORE_AND_SUPPORTING_CHECKS
                    ),
                )
                .evaluate(serialized, {"local": "local"})
                .allowed
            )
            # A baseline with only unowned contracts must not become a skipped check.
            shutil.rmtree(baseline / "orders")
            unowned = await prepare(target, baseline)
            report = await analyze(unowned, Pillar.LOGICAL, include_supporting_checks=True)
            result = next(
                result
                for result in report.analysis.results
                if result.validator_name == direct.validator_name
            )
            self.assertIsNotNone(result.failure_reason)
            self.assertTrue(result.coverage)

    async def test_resolver_bytes_invalidate_saved_preparation(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            prepared = await prepare(target)
            artifact = target.parent / "fingerprint.json"
            prepared.save(artifact)
            read_bytes = Path.read_bytes
            resolver = PROJECT_ROOT / "orchestrator/core/discovery/resolution.py"

            def changed(path):
                data = read_bytes(path)
                return data + b"\n# changed alias resolution\n" if path == resolver else data

            with patch.object(Path, "read_bytes", changed):
                self.assertNotEqual(rules_fingerprint(), prepared.rule_fingerprint)
                with self.assertRaisesRegex(ValueError, "rules changed"):
                    prepared.verify()
                with self.assertRaisesRegex(ValueError, "rules changed"):
                    PreparedAnalysis.load(artifact, target)
