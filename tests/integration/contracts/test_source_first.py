"""Source checks survive deployment uncertainty without inventing effective contracts."""

import os
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.models import Pillar
from orchestrator.pipeline.policy import DecisionPolicy
from tests.support.environment import tool_environment
from tests.support.ingestion import captured_model


class SourceFirstTests(unittest.IsolatedAsyncioTestCase):
    def application(self, root):
        java = root / "src/main/java/example"
        java.mkdir(parents=True)
        (root / "pom.xml").write_text(
            "<project><groupId>example</groupId><artifactId>app</artifactId><version>1</version><dependencies><dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId></dependency></dependencies></project>"
        )
        (java / "Resource.java").write_text(
            'package example; import org.springframework.web.bind.annotation.*; @RestController public class Resource { @GetMapping("/items") public String get() { return "ok"; } }'
        )

    async def test_uncertain_deployments_do_not_block_source_checks_after_removal(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            root = Path(temporary).resolve()
            target = root / "app"
            self.application(target)
            for name in ("dev", "prod"):
                directory = target / name
                directory.mkdir()
                (directory / "compose.yaml").write_text(
                    f"services:\n  app:\n    build: ..\n    environment:\n      SPRING_PROFILES_ACTIVE: {name}\n"
                )
            model = await captured_model(target)
            self.assertIsNone(model.deployment)
            self.assertEqual(len(model.rest.endpoints), 1)
            self.assertTrue(any("alternatives" in gap.detail for gap in model.coverage))
            target.rename(root / "relocated")
            reports = [await analyze(model, pillar) for pillar in Pillar]
            logical = next(report for report in reports if report.pillar is Pillar.LOGICAL)
            self.assertFalse(any(result.failure_reason for result in logical.analysis.results))
            self.assertFalse(logical.coverage_complete)
            self.assertTrue(DecisionPolicy().evaluate(reports).allowed)
            self.assertFalse(
                DecisionPolicy(require_complete_coverage=True).evaluate(reports).allowed
            )
            changed = [replace(reports[0], source_fingerprint="forged"), *reports[1:]]
            self.assertFalse(DecisionPolicy().evaluate(changed).allowed)

    async def test_source_baseline_is_captured_independently(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            root = Path(temporary).resolve()
            before, after = root / "before", root / "after"
            self.application(before)
            shutil.copytree(before, after)
            declaration = after / "src/main/java/example/Resource.java"
            declaration.write_text(declaration.read_text().replace("/items", "/new-items"))
            model = await captured_model(after, before)
            self.assertTrue(model.baseline_present)
            self.assertNotEqual(model.source_fingerprint, model.baseline_fingerprint)
            self.assertEqual(model.rest.endpoints[0].paths, ("/new-items",))
            self.assertTrue(
                all(
                    "/items" in item.decode()["paths"]
                    for item in model.baseline_generated_contracts
                )
            )
            self.assertTrue(
                all("/new-items" in item.decode()["paths"] for item in model.generated_contracts)
            )

    async def test_optional_context_does_not_narrow_apps_or_require_baseline_pairing(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            root = Path(temporary).resolve()
            before = root / "before"
            for name in ("api", "worker"):
                self.application(before / name)
                resources = before / name / "src/main/resources"
                resources.mkdir()
                (resources / "application.properties").write_text(
                    "spring.profiles.active=fixture\n"
                )
            after = root / "after"
            shutil.copytree(before, after)
            (after / "compose.yaml").write_text(
                "services:\n  api:\n    build: ./api\n    environment: {SPRING_PROFILES_ACTIVE: fixture}\n"
            )
            model = await captured_model(after, before)
            self.assertEqual({service.root for service in model.services}, {"api", "worker"})
            self.assertEqual(
                {endpoint.file.split("/")[0] for endpoint in model.rest.endpoints},
                {"api", "worker"},
            )
            self.assertTrue(model.baseline_present)
            self.assertIsNotNone(model.deployment)
            self.assertNotEqual(model.source_fingerprint, model.baseline_fingerprint)

    async def test_malformed_optional_deployment_retains_source_findings(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            root = Path(temporary).resolve()
            source = root / "source"
            self.application(source)
            (source / "compose.yaml").write_text("services: [invalid")
            model = await captured_model(source)
            self.assertEqual(len(model.rest.endpoints), 1)
            self.assertFalse(model.ingestion_failures)
            self.assertTrue(any("deployment" in item.detail.lower() for item in model.coverage))
            explicit = source / "invalid-context.json"
            explicit.write_text("{invalid explicit context")
            with self.assertRaises(ValueError):
                await captured_model(source, deployment_context=explicit)

    async def test_diagnostic_rewording_cannot_enable_or_disable_automatic_context(self):
        from orchestrator.core.discovery.deployment_selection import deployment_selections

        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            source = Path(temporary).resolve()
            self.application(source)
            resources = source / "src/main/resources"
            resources.mkdir()
            (resources / "application.properties").write_text("server.servlet.context-path=/api\n")
            (source / "compose.yaml").write_text(
                "services:\n  app:\n    build: .\n    environment: {SPRING_PROFILES_ACTIVE: fixture}\n"
            )
            original = await captured_model(source)
            self.assertIsNotNone(original.deployment)

            def reword(root):
                return tuple(
                    replace(s, limits=("Cosmetic diagnostic rewording.",))
                    for s in deployment_selections(root)
                )

            with patch(
                "orchestrator.core.discovery.deployment_selection.deployment_selections",
                side_effect=reword,
            ):
                changed = await captured_model(source)
            self.assertEqual(changed.deployment, original.deployment)
            self.assertEqual(changed.generated_contracts, original.generated_contracts)
            self.assertEqual(changed.deployment.services[0].profile, "fixture")

            def unavailable(root):
                return tuple(
                    replace(s, automatic_context_eligible=False, limits=())
                    for s in deployment_selections(root)
                )

            with patch(
                "orchestrator.core.discovery.deployment_selection.deployment_selections",
                side_effect=unavailable,
            ):
                blocked = await captured_model(source)
            self.assertIsNone(blocked.deployment)
            self.assertEqual(len(blocked.rest.endpoints), 1)
            self.assertTrue(any("alternatives" in issue.detail for issue in blocked.coverage))
            self.assertFalse(blocked.ingestion_failures)
