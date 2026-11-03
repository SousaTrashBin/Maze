"""Real extraction shares naming decisions across contracts, graphs and preparation."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.logical_analysis.contracts.rest_compatibility import (
    RestCompatibilityValidator,
)
from tests.support.environment import tool_environment
from tests.support.ingestion import captured_model


class ServiceNamingIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_alias_spelling_preserves_contracts_and_edges(self):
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
            model = await captured_model(target)
            self.assertEqual(
                {(c.source, c.destination) for c in model.calls},
                {("orders", "payment_service"), ("payment_service", "orders")},
            )
            self.assertEqual(
                {op.destination for op in model.rest.operations},
                {"orders", "payment_service"},
            )
            result = await RestCompatibilityValidator().validate(model)
            self.assertFalse(result.violations)
