"""A one-service input retains self-calls and independent API evolution evidence."""

import shutil
import tempfile
import unittest
from pathlib import Path

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.results import AnalysisStatus
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.models import Pillar
from orchestrator.pipeline.policy import DecisionPolicy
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

    async def test_legacy_properties_preserve_configuration_and_architecture_coverage(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary).resolve() / "source"
            shutil.copytree(FIXTURES / "preparation/maven/spring", target)
            relative = "api/src/main/resources/application.properties"
            properties = target / relative
            jdbc = "spring.datasource.url=jdbc:postgresql://10.0.0.5:5432/shop"
            content = properties.read_bytes() + b"\nfixture.label=caf\xe9\n" + jdbc.encode() + b"\n"
            properties.write_bytes(content)
            model = await captured_model(target)
            self.assertFalse(model.ingestion_failures)
            self.assertIsNotNone(model.architecture)
            self.assertEqual(model.configuration["api"]["fixture.label"], "café")
            (finding,) = [row for row in model.hardcoded_endpoints if row.file == relative]
            self.assertEqual(finding.line_content, jdbc)
            self.assertIn(jdbc, [source.content for source in finding.presentation.sources])
            (database,) = model.databases.references
            self.assertEqual(database.identity, "postgres://10.0.0.5:5432/shop")
            self.assertEqual(database.sources[0].file, relative)
            self.assertEqual(properties.read_bytes(), content)

    async def test_baseline_discovery_gap_does_not_fail_openapi_diff(self):
        with tempfile.TemporaryDirectory() as temporary:
            current, baseline = Path(temporary) / "current", Path(temporary) / "baseline"
            for root in (current, baseline):
                root.mkdir()
                (root / "pyproject.toml").write_text('[project]\nname = "fixture"\n')
            (baseline / "Dockerfile").write_text("# comment only\n")

            model = await captured_model(current, baseline)
            reports = tuple([await analyze(model, pillar) for pillar in Pillar])
            logical = reports[0]
            diff = next(
                r for r in logical.analysis.results if r.check_id == LogicalCheckId.OPENAPI_DIFF
            )
            self.assertIs(diff.status, AnalysisStatus.SKIPPED)
            self.assertTrue(DecisionPolicy().evaluate(reports).allowed)
            self.assertTrue(
                any(
                    gap.file == "Dockerfile" and "Baseline" in gap.detail
                    for result in logical.analysis.results
                    for gap in result.coverage
                )
            )
