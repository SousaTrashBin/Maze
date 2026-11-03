"""Captured graph, protobuf and baseline ownership remain available to every pillar."""

import json
import os
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import yaml

from orchestrator.core.contracts.buf import compare_buf
from orchestrator.core.source import source_identity
from orchestrator.logical_analysis.contracts.openapi_diff import OpenApiDiffValidator
from orchestrator.logical_analysis.graph.cyclic_dependency import CyclicDependencyValidator
from orchestrator.pipeline.policy import DecisionPolicy
from tests.support.applications import microservices
from tests.support.environment import tool_environment
from tests.support.ingestion import captured_model
from tests.support.paths import BASELINE
from tests.support.reports import reports


class CapturedEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_rpc_method_removal_is_compared_after_sources_are_removed(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            baseline = target.parent / "rpc-baseline"
            source = (
                'syntax="proto3"; package shop; message Request {} message Reply {} '
                "service Shop { rpc Kept(Request) returns(Reply); rpc Removed(Request) returns(Reply); }"
            )
            (target / "orders/shop.proto").write_text(source)
            shutil.copytree(target, baseline)
            (target / "orders/shop.proto").write_text(
                source.replace("rpc Removed(Request) returns(Reply);", "")
            )
            before = source_identity(target)
            model = await captured_model(target, baseline)
            self.assertEqual(source_identity(target), before)
            shutil.rmtree(target)
            shutil.rmtree(baseline)
            findings, _, _ = await compare_buf(model.buf)
            self.assertEqual(
                [f.rule_id for f in findings if f.rule_id == "maze:grpc-method-retained"],
                ["maze:grpc-method-retained"],
            )

    async def test_exchange_preserves_full_cycles_and_unresolved_destinations(self):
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
            model = await captured_model(target)
            call = next(call for call in model.calls if call.check_id == "rest-exchange")
            self.assertEqual(
                (call.source, call.destination, call.file.name, call.line),
                ("orders", "payments", "ExchangeClient.java", 1),
            )
            self.assertTrue(any("exchange" in c.detail for c in model.rest.coverage))
            result = await CyclicDependencyValidator().validate(model)
            self.assertTrue(any("Cyclic service dependency" in v.issue for v in result.violations))
            client.write_text(client.read_text().replace('"http://payments/items"', "ENDPOINT"))
            unresolved = await captured_model(target)
            self.assertEqual(
                {s.name for s in unresolved.services}, {"inventory", "orders", "payments"}
            )
            self.assertTrue(
                any(
                    c.check_id == "rest-exchange" and c.destination is None
                    for c in unresolved.calls
                )
            )
            self.assertIn(("orders", "payments"), model.edges)

    async def test_baseline_ownership_gaps_remain_explicit_and_strict_policy_blocks_them(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            baseline = target.parent / "baseline"
            shutil.copytree(BASELINE, baseline)
            document = yaml.safe_load((baseline / "orders/openapi.yaml").read_text())
            (baseline / "unknown-service-openapi.json").write_text(json.dumps(document))
            model = await captured_model(target, baseline)
            gap = next(
                c
                for c in model.baseline_contract_coverage
                if c.file == "unknown-service-openapi.json"
            )
            direct = await OpenApiDiffValidator().validate(model)
            self.assertTrue(
                any(c.file == gap.file and "Baseline contract" in c.detail for c in direct.coverage)
            )
            # Isolate ownership coverage from unrelated source limitations and failures.
            complete = reports()
            logical = complete[0]
            results = tuple(
                replace(row, coverage=(gap,)) if row.check_id == direct.check_id else row
                for row in logical.analysis.results
            )
            complete = (
                replace(logical, analysis=replace(logical.analysis, results=results)),
                *complete[1:],
            )
            self.assertTrue(DecisionPolicy().evaluate(complete).allowed)
            self.assertFalse(
                DecisionPolicy(require_complete_coverage=True).evaluate(complete).allowed
            )
            shutil.rmtree(baseline / "orders")
            unowned = await captured_model(target, baseline)
            result = await OpenApiDiffValidator().validate(unowned)
            self.assertIsNotNone(result.failure_reason)
            self.assertTrue(result.coverage)
            self.assertIsNone(result.skipped_reason)

    async def test_ingestion_owns_candidate_and_baseline_generation_coverage_once(self):
        from collections import Counter

        from orchestrator.core.analysis.contracts import contract_facts
        from orchestrator.core.contracts.generation import generation_coverage
        from tests.support.applications import autooas_subject

        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            root = Path(temporary).resolve()
            target, baseline = root / "source", root / "baseline"
            autooas_subject(target)
            shutil.copytree(target, baseline)
            model = await captured_model(target, baseline)
            self.assertEqual({c.service for c in model.generated_contracts}, {"spring", "quarkus"})
            self.assertEqual(
                {c.service for c in model.baseline_generated_contracts}, {"spring", "quarkus"}
            )
            for old, contracts, owned in (
                (False, model.generated_contracts, model.contract_coverage),
                (True, model.baseline_generated_contracts, model.baseline_contract_coverage),
            ):
                with self.subTest(baseline=old):
                    expected = Counter(owned)
                    self.assertTrue(expected)
                    for contract in contracts:
                        self.assertEqual(expected[generation_coverage(contract)], 1)
                    for prefer_declared in (False, True):
                        selected = contract_facts(
                            model, baseline=old, prefer_declared=prefer_declared
                        )
                        self.assertEqual(Counter(selected.coverage), expected)
            shutil.rmtree(target)
            shutil.rmtree(baseline)
            result = await OpenApiDiffValidator().validate(model)
            self.assertFalse(result.violations)
            self.assertIsNone(result.failure_reason)
            for contract in model.baseline_generated_contracts:
                issue = generation_coverage(contract)
                self.assertEqual(
                    result.coverage.count(
                        replace(issue, detail="Baseline contract: " + issue.detail)
                    ),
                    1,
                )
