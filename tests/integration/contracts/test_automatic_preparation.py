"""Automatic manifests feed real extraction and portable verification."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.discovery.compose import read_compose
from orchestrator.core.source import source_identity
from tests.support.environment import tool_environment
from tests.support.ingestion import captured_model
from tests.support.paths import FIXTURES


class AutomaticPreparationTests(unittest.IsolatedAsyncioTestCase):
    async def test_docker_arguments_copy_ownership_and_launch_feed_real_preparation(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            root = Path(temporary).resolve()
            target = root / "source"
            shutil.copytree(FIXTURES / "labeled/provider-drift/spring-agreement", target)
            (target / "generation.json").unlink()
            (target / "Dockerfile").write_text(
                "FROM java\nARG MODULE\nARG PROFILE=docker\nARG PREFIX=/edge\n"
                "ENV SPRING_PROFILES_ACTIVE=$PROFILE SERVER_SERVLET_CONTEXT_PATH=$PREFIX\n"
                "COPY ${MODULE}/target/*.jar /app/\nRUN touch must-not-run\n"
                'ENTRYPOINT ["java"]\nCMD ["-jar", "/app/application.jar"]\n'
            )
            (target / "compose.yaml").write_text(
                "services:\n"
                + "".join(
                    f"  {module}:\n    build: {{context: ., args: {{MODULE: {module}}}}}\n"
                    '    command: ["-Xmx128m", "-jar", "/app/application.jar"]\n'
                    for module in ("producer", "consumer")
                )
            )
            self.assertEqual(
                {s.root for s in read_compose(target).services}, {"producer", "consumer"}
            )
            model = await captured_model(target)
            provider = model.generated_contracts[0]
            self.assertEqual(provider.service, "producer")
            self.assertEqual(provider.profile, "docker")
            self.assertEqual(provider.context_path, "/edge")
            self.assertFalse((target / "must-not-run").exists())

    async def test_real_client_destinations_respect_compose_network_scope(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            root = Path(temporary).resolve()
            target = root / "source"
            shutil.copytree(FIXTURES / "labeled/provider-drift/spring-agreement", target)
            for network, expected in (("front", "producer"), ("back", None)):
                (target / "compose.yaml").write_text(
                    f"services:\n  consumer:\n    build: ./consumer\n    networks: [front]\n  producer:\n    build: ./producer\n    networks: [{network}]\nnetworks: {{front: {{}}, back: {{}}}}\n"
                )
                model = await captured_model(target)
                clients = [c for c in model.rest.clients if c.source == "consumer"]
                self.assertTrue(clients)
                self.assertTrue(all(c.destination == expected for c in clients))

    async def test_candidate_and_baseline_generate_without_handwritten_manifests(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            directory = Path(temporary).resolve()
            candidate, baseline = directory / "candidate", directory / "baseline"
            shutil.copytree(FIXTURES / "labeled/provider-drift/spring-agreement", candidate)
            (candidate / "generation.json").unlink()
            properties = candidate / "producer/src/main/resources/application.properties"
            properties.write_text(properties.read_text() + "\nspring.profiles.active=fixture\n")
            shutil.copytree(candidate, baseline)
            source = next((baseline / "producer").rglob("Provider.java"))
            source.write_text(source.read_text().replace("/items", "/previous"))
            original = source_identity(candidate), source_identity(baseline)
            model = await captured_model(candidate, baseline)
            self.assertEqual(len(model.generated_contracts), 1)
            self.assertEqual(len(model.baseline_generated_contracts), 1)
            self.assertIn("/previous", model.baseline_generated_contracts[0].decode()["paths"])
            self.assertEqual((source_identity(candidate), source_identity(baseline)), original)

    async def test_conventional_build_framework_matrix_has_owned_source_declarations(self):

        with tempfile.TemporaryDirectory(), patch.dict(os.environ, tool_environment()):
            for build in ("maven", "gradle"):
                for framework in ("spring", "quarkus"):
                    with self.subTest(build=build, framework=framework):
                        original = FIXTURES / "preparation" / build / framework
                        model = await captured_model(original)
                        self.assertEqual({s.root for s in model.services}, {"api"})
                        self.assertEqual(len(model.rest.endpoints), 1)
                        self.assertIn("/v1/hello", model.rest.endpoints[0].paths)
                        self.assertTrue(
                            all(
                                item.engine.value == "autooas" for item in model.generated_contracts
                            )
                        )
