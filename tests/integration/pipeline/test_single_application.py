"""A one-service input retains self-calls and independent API evolution evidence."""

import shutil
import tempfile
import unittest
from pathlib import Path

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.models import Pillar
from tests.support.ingestion import captured_model
from tests.support.paths import FIXTURES


class SingleApplicationIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_single_service_retains_self_call_and_cycle_finding(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            target = root / "source"
            shutil.copytree(FIXTURES / "preparation/maven/spring", target)
            source = target / "api/src/main/java/example/Api.java"
            source.write_text(
                source.read_text()
                .replace(
                    "private Value value;",
                    "private Value value; private final org.springframework.web.client.RestTemplate client = new org.springframework.web.client.RestTemplate();",
                )
                .replace(
                    'return "hello";',
                    'return client.getForObject("http://api/api/v1/hello", String.class);',
                )
            )
            model = await captured_model(target)
            self.assertEqual({s.name for s in model.services}, {"api"})
            self.assertIn(("api", "api"), model.edges)
            report = await analyze(model, Pillar.LOGICAL)
            cycle = next(
                r for r in report.analysis.results if r.check_id == LogicalCheckId.CYCLIC_DEPENDENCY
            )
            self.assertTrue(cycle.violations)
            self.assertIn(("api", "api"), model.edges)

    async def test_generated_only_baseline_reports_public_api_removal(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            current, previous = root / "current", root / "previous"
            shutil.copytree(FIXTURES / "preparation/maven/spring", current)
            properties = current / "api/src/main/resources/application.properties"
            properties.write_text(properties.read_text() + "\nspring.profiles.active=fixture\n")
            shutil.copytree(current, previous)
            old_api = previous / "api/src/main/java/example/Api.java"
            old_api.write_text(old_api.read_text().replace("/v1/hello", "/v1/previous"))
            model = await captured_model(current, previous)
            self.assertFalse(model.baseline_contracts)
            self.assertTrue(model.baseline_generated_contracts)
            shutil.rmtree(current)
            shutil.rmtree(previous)
            report = await analyze(model, Pillar.LOGICAL)
            evolution = next(
                r for r in report.analysis.results if r.check_id == LogicalCheckId.OPENAPI_DIFF
            )
            self.assertIsNone(evolution.skipped_reason)
            self.assertTrue(evolution.violations)
