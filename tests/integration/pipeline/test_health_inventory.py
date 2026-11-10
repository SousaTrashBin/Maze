"""Real selected deployments retain container-specific health facts in the frozen model."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from orchestrator.core.discovery.health import HealthState
from orchestrator.logical_analysis.infrastructure.health import HealthDeclarationValidator
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.ingestion import build_application_model
from orchestrator.pipeline.models import Pillar


class HealthInventoryTests(unittest.IsolatedAsyncioTestCase):
    def application(self, root):
        java = root / "src/main/java"
        java.mkdir(parents=True)
        (java / "App.java").write_text(
            "import org.springframework.boot.autoconfigure.SpringBootApplication; @SpringBootApplication class App {}"
        )
        (root / "pom.xml").write_text(
            "<project><artifactId>app</artifactId><dependencies><dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId></dependency></dependencies><build><plugins><plugin><groupId>org.codehaus.mojo</groupId><artifactId>exec-maven-plugin</artifactId><configuration><executable>docker</executable><arguments><argument>build</argument><argument>-f</argument><argument>Dockerfile</argument><argument>-t</argument><argument>example/app</argument><argument>.</argument></arguments></configuration></plugin></plugins></build></project>"
        )
        (root / "Dockerfile").write_text(
            'FROM scratch\nENV SPRING_PROFILES_ACTIVE=default\nHEALTHCHECK CMD echo SECRET_CANARY\nENTRYPOINT ["java", "App"]\n'
        )

    async def test_selected_compose_health_and_disabled_override_are_model_only(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve() / "source"
            self.application(root)
            (root / "compose.yaml").write_text("services: {app: {build: .}}")
            model = await build_application_model(root)
            self.assertFalse(model.ingestion_failures)
            self.assertEqual(len(model.health.deployments), 1)
            self.assertEqual(model.health.deployments[0].checks[0].state, HealthState.DECLARED)
            (root / "compose.override.yaml").write_text(
                "services: {app: {healthcheck: {disable: true}}}"
            )
            disabled = await build_application_model(root)
            self.assertFalse(disabled.ingestion_failures)
            self.assertEqual(disabled.health.deployments[0].checks[0].state, HealthState.DISABLED)
            shutil.rmtree(root)
            with patch.object(Path, "open", side_effect=AssertionError("model-only")):
                enabled_result = await HealthDeclarationValidator().validate(model)
                disabled_result = await HealthDeclarationValidator().validate(disabled)
                report = await analyze(disabled, Pillar.LOGICAL, include_supporting_checks=True)
            self.assertFalse(enabled_result.violations)
            self.assertEqual(len(disabled_result.violations), 1)
            self.assertNotIn(
                "SECRET_CANARY", str(enabled_result.to_dict()) + str(disabled_result.to_dict())
            )
            assert report.analysis is not None
            self.assertEqual(len(report.analysis.results), 21)

    async def test_selected_kubernetes_probes_do_not_borrow_sidecar_or_image_health(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve() / "source"
            self.application(root)
            (root / "app.yaml").write_text(
                yaml.safe_dump(
                    {
                        "apiVersion": "v1",
                        "kind": "Pod",
                        "metadata": {"name": "app"},
                        "spec": {
                            "containers": [
                                {
                                    "name": "app",
                                    "image": "example/app",
                                    "readinessProbe": {"httpGet": {"port": 8080, "path": "/ready"}},
                                    "startupProbe": {"exec": {"command": []}},
                                },
                                {
                                    "name": "sidecar",
                                    "image": "other/sidecar",
                                    "livenessProbe": {
                                        "exec": {"command": ["echo", "SECRET_CANARY"]}
                                    },
                                },
                            ]
                        },
                    }
                )
            )
            model = await build_application_model(root)
            self.assertFalse(model.ingestion_failures)
            self.assertIsNotNone(model.deployment)
            self.assertEqual(len(model.health.deployments), 1, model.health)
            deployment = model.health.deployments[0]
            self.assertTrue(deployment.subject.endswith("/app"))
            self.assertEqual(
                {c.kind: c.state for c in deployment.checks},
                {
                    "livenessProbe": HealthState.ABSENT,
                    "readinessProbe": HealthState.DECLARED,
                    "startupProbe": HealthState.UNKNOWN,
                },
            )
            shutil.rmtree(root)
            with patch.object(Path, "open", side_effect=AssertionError("model-only")):
                result = await HealthDeclarationValidator().validate(model)
            self.assertEqual(len(result.violations), 1)
            self.assertEqual(len(result.coverage), 1)
            self.assertNotIn("SECRET_CANARY", str(result.to_dict()))
