"""Baseline acquisition keeps qualified contracts without unrelated detectors."""

import asyncio
import os
import shutil
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import AsyncMock, patch

from orchestrator.core.contracts.buf import compare_buf
from orchestrator.core.source import source_identity
from orchestrator.logical_analysis.contracts.openapi_diff import OpenApiDiffValidator
from orchestrator.pipeline import ingestion
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.models import Pillar
from orchestrator.pipeline.policy import DecisionPolicy
from tests.support.applications import autooas_subject, microservices
from tests.support.environment import tool_environment
from tests.support.ingestion import captured_model


class BaselineContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_independent_generated_contracts_and_rpc_survive_without_baseline_detectors(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            target, baseline = Path(temporary) / "source", Path(temporary) / "previous"
            autooas_subject(target)
            (target / "spring/openapi.json").unlink()
            proto = (
                'syntax="proto3"; package shop; message Request {} message Reply {} '
                "service Shop { rpc Removed(Request) returns(Reply); }"
            )
            (target / "spring/shop.proto").write_text(proto)
            shutil.copytree(target, baseline)
            (target / "spring/shop.proto").write_text(
                proto.replace("rpc Removed(Request) returns(Reply);", "")
            )
            for framework in ("spring", "quarkus"):
                provider = target / framework / "src/main/java/example/Resource.java"
                provider.write_text(provider.read_text().replace('"/items"', '"/current"'))
                config = baseline / framework / "src/main/resources/application.properties"
                config.write_text(config.read_text().replace("/edge", "/old"))
            original = source_identity(baseline)
            with ExitStack() as stack:
                spies = []
                for name in (
                    "run_semgrep_many",
                    "extract_topology",
                    "extract_databases",
                    "extract_resilience",
                ):
                    real = getattr(ingestion, name)
                    if name == "extract_resilience":

                        def guarded(root, *args, _real=real, **kwargs):
                            self.assertEqual(root.name, "candidate", "unrelated baseline detector")
                            return _real(root, *args, **kwargs)

                        spy = stack.enter_context(
                            patch.object(ingestion, name, side_effect=guarded)
                        )
                    else:

                        async def guarded(root, *args, _real=real, **kwargs):
                            self.assertEqual(root.name, "candidate", "unrelated baseline detector")
                            return await _real(root, *args, **kwargs)

                        spy = stack.enter_context(
                            patch.object(ingestion, name, new=AsyncMock(side_effect=guarded))
                        )
                    spies.append(spy)
                model = await captured_model(target, baseline)
                self.assertTrue(all(spy.call_count == 1 for spy in spies))
            self.assertEqual(source_identity(baseline), original)
            self.assertEqual(model.baseline_fingerprint, original)
            self.assertFalse(model.ingestion_failures)
            self.assertFalse(
                model.baseline_contracts
            )  # Generated-only evolution remains supported.
            self.assertEqual(
                {c.service for c in model.baseline_generated_contracts}, {"spring", "quarkus"}
            )
            self.assertTrue(
                all(c.context_path == "/old" for c in model.baseline_generated_contracts)
            )
            self.assertTrue(all(c.context_path == "/edge" for c in model.generated_contracts))
            shutil.rmtree(target)
            shutil.rmtree(baseline)
            result = await OpenApiDiffValidator().validate(model)
            self.assertIsNone(result.failure_reason)
            self.assertTrue(result.violations)
            self.assertTrue(all(v.severity.value == "ERROR" for v in result.violations))
            findings, _, _ = await compare_buf(model.buf)
            self.assertTrue(any(v.rule_id == "maze:grpc-method-retained" for v in findings))

    async def test_required_baseline_engines_preserve_failures_and_cancellation(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            baseline = target.parent / "previous"
            shutil.copytree(target, baseline)
            for name, failure, expected in (
                ("generate_contracts", ValueError("broken provider"), "Provider extraction failed"),
                ("extract_buf", ValueError("broken descriptor"), "Protobuf extraction failed"),
                ("generate_contracts", asyncio.CancelledError(), None),
            ):
                with self.subTest(engine=name, expected=expected):
                    real = getattr(ingestion, name)

                    async def selected(root, *args, _real=real, _failure=failure, **kwargs):
                        if root.name == "baseline":
                            raise _failure
                        return await _real(root, *args, **kwargs)

                    with patch.object(ingestion, name, new=AsyncMock(side_effect=selected)):
                        if expected is None:
                            with self.assertRaises(asyncio.CancelledError):
                                await captured_model(target, baseline)
                        else:
                            model = await captured_model(target, baseline)
                            self.assertTrue(
                                any(
                                    s.startswith("Baseline: " + expected)
                                    for s in model.ingestion_failures
                                )
                            )
                            reports = tuple([await analyze(model, pillar) for pillar in Pillar])
                            decision = DecisionPolicy().evaluate(reports)
                            self.assertFalse(decision.allowed)
                            self.assertTrue(decision.operational_failure)
                            if name == "extract_buf":
                                self.assertTrue(model.buf_failure)
                                self.assertTrue(model.buf.coverage)
            (baseline / "orders/pom.xml").write_bytes(b"private-baseline-secret\xff")
            incomplete = await captured_model(target, baseline)
            self.assertTrue(any(s.startswith("Baseline: ") for s in incomplete.ingestion_failures))
            self.assertTrue(
                any(c.file == "orders/pom.xml" for c in incomplete.baseline_contract_coverage)
            )
            reports = tuple([await analyze(incomplete, pillar) for pillar in Pillar])
            decision = DecisionPolicy().evaluate(reports)
            self.assertFalse(decision.allowed)
            self.assertTrue(decision.operational_failure)
            self.assertNotIn("private-baseline-secret", str([r.to_dict() for r in reports]))
