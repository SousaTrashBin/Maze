"""Source calls use routing contracts without turning deployment cycles into calls."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.pipeline.ingestion import build_application_model
from tests.support.environment import tool_environment
from tests.support.paths import FIXTURES


class GatewayContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_routes_startup_and_storage_are_separate_from_real_calls(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            root = Path(temporary).resolve()
            target = root / "source"
            shutil.copytree(FIXTURES / "labeled/provider-drift/spring-agreement", target)
            (target / "generation.json").unlink()
            consumer_pom = target / "consumer/pom.xml"
            consumer_pom.write_text(
                consumer_pom.read_text().replace(
                    "</project>",
                    "<dependencies><dependency><groupId>org.springframework.cloud</groupId><artifactId>spring-cloud-starter-openfeign</artifactId></dependency></dependencies></project>",
                )
            )
            peer = target / "consumer/src/main/java/example/Peer.java"
            peer.write_text(
                peer.read_text().replace(
                    "http://producer:8080/api", "http://gateway:8080/api/payments"
                )
            )
            gateway = target / "gateway/src/main/resources"
            gateway.mkdir(parents=True)
            (target / "gateway/pom.xml").write_text(
                "<project><artifactId>gateway</artifactId><dependencies><dependency><groupId>org.springframework.cloud</groupId><artifactId>spring-cloud-starter-gateway</artifactId></dependency></dependencies></project>"
            )
            (gateway / "application.yaml").write_text("""spring:
  application:
    name: gateway
  cloud:
    gateway:
      routes:
      - id: backend
        uri: lb://producer
        predicates: [Path=/api/payments/**]
        filters: [StripPrefix=2, PrefixPath=/api]
      - id: reverse-routing-only
        uri: lb://consumer
        predicates: [Path=/callback/**]
""")
            (target / "compose.yaml").write_text(
                "services:\n  gateway: {build: ./gateway, depends_on: [producer]}\n  producer: {build: ./producer, depends_on: [gateway]}\n  consumer: {build: ./consumer, volumes: ['shared:/data']}\nvolumes: {shared: {}}\n"
            )
            model = await build_application_model(target)
            self.assertIsNotNone(model.deployment)
            self.assertTrue(model.deployment.routes)
            self.assertEqual(model.edges, (("consumer", "gateway"),))
            self.assertEqual(model.rest.operations[0].contract_owner, "producer")
            self.assertEqual(model.rest.operations[0].contract_path, "/api/items")
            self.assertTrue(model.deployment.relationships)
