"""Real extraction shares naming decisions across contracts, graphs and preparation."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.analysis.cache import extraction_scope
from orchestrator.logical_analysis.contracts.rest_compatibility import (
    RestCompatibilityValidator,
)
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support.environment import tool_environment


class ServiceNamingIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_alias_spelling_preserves_contracts_edges_and_affected_consumers(self):
        with (
            tempfile.TemporaryDirectory(prefix="maze-naming-") as directory,
            patch.dict(os.environ, tool_environment()),
        ):
            root = Path(directory)
            target = root / "source"
            for name in ("orders", "payment_service"):
                service = target / name
                (service / "src/main/java").mkdir(parents=True)
                (service / "build.gradle").write_text("plugins { id 'java' }")
            (target / "orders/src/main/java/Client.java").write_text(
                '@org.springframework.cloud.openfeign.FeignClient(name="PaymentService", url="http://PaymentClient") interface Client { @GetMapping("/items") Integer fetch(); }'
            )
            (target / "payment_service/src/main/java/Return.java").write_text(
                '@org.eclipse.microprofile.rest.client.inject.RegisterRestClient(baseUri="http://Orders") interface Return { @GET @Path("/items") Integer fetch(); }'
            )
            generated = target / "docs/generated"
            generated.mkdir(parents=True)
            spec = {
                "openapi": "3.0.3",
                "info": {"title": "Items", "version": "1"},
                "paths": {
                    "/items": {
                        "get": {
                            "responses": {
                                "200": {
                                    "description": "OK",
                                    "content": {
                                        "application/json": {"schema": {"type": "integer"}}
                                    },
                                }
                            }
                        }
                    }
                },
            }
            (generated / "PaymentService_openapi.json").write_text(json.dumps(spec))
            (target / "orders/openapi.json").write_text(json.dumps(spec))
            prepared = await prepare(target, changes=("payment_service/build.gradle",))
            self.assertEqual(prepared.affected, ("orders", "payment_service"))
            self.assertEqual(
                {(c.source, c.destination) for c in prepared.model.calls},
                {("orders", "payment_service"), ("payment_service", "orders")},
            )
            self.assertEqual(
                {op.destination for op in prepared.model.rest.operations},
                {"orders", "payment_service"},
            )
            artifact = root / "prepared.json"
            prepared.save(artifact)
            restored = PreparedAnalysis.load(artifact, target)
            self.assertEqual(restored.model, prepared.model)
            with extraction_scope(restored.validator_cache()):
                result = await RestCompatibilityValidator().validate(target)
            self.assertFalse(result.violations)
            self.assertFalse(result.coverage)
