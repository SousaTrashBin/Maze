"""Real JavaParser request facts remain conservative and portable across jobs."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.communication.http import rest_facts
from orchestrator.core.tooling.errors import ScanError
from orchestrator.logical_analysis.contracts.rest_compatibility import (
    RestCompatibilityValidator,
)
from tests.support.applications import microservices
from tests.support.environment import tool_environment
from tests.support.ingestion import captured_model
from tests.support.paths import PROJECT_ROOT


class RequestExtractionTests(unittest.IsolatedAsyncioTestCase):
    async def test_request_facts_survive_source_removal(self):
        source = PROJECT_ROOT / "tests/fixtures/labeled/cross-service/quarkus-request-dto-mismatch"
        with (
            tempfile.TemporaryDirectory(prefix="maze-request-") as directory,
            patch.dict(os.environ, tool_environment()),
        ):
            root = Path(directory)
            target = root / "source"
            shutil.copytree(source, target)
            model = await captured_model(target)
            operation = model.rest.operations[0]
            self.assertEqual(operation.request_type, "Item")
            self.assertEqual(operation.request_media, ("application/json",))
            self.assertTrue(operation.request_present)
            target.rename(root / "relocated")
            with patch(
                "orchestrator.core.java.extraction.run_tool",
                side_effect=ScanError("Must reuse captured facts"),
            ):
                result = await RestCompatibilityValidator().validate(model)
            self.assertEqual(len(result.violations), 1, [v.issue for v in result.violations])
            self.assertIn("request field name", result.violations[0].issue)

    async def test_custom_client_policy_and_resttemplate_calls_do_not_guess_bodies(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            for file in target.rglob("*.java"):
                file.unlink()
            java = target / "orders/src/main/java"
            (java / "Feign.java").write_text(
                '@org.springframework.cloud.openfeign.FeignClient(name="payments", configuration=CustomEncoder.class) interface Client { @PostMapping(value="/items", consumes="application/json") Integer send(@RequestBody Double body); }'
            )
            (java / "Quarkus.java").write_text(
                '@org.eclipse.microprofile.rest.client.inject.RegisterRestClient(baseUri="http://payments") interface Other { @POST @Path("/items") @Consumes("application/json") Integer send(Double body); @ClientObjectMapper static Object mapper(Object original) { return original; } }'
            )
            (java / "Template.java").write_text(
                'class Template { org.springframework.web.client.RestTemplate rest; @Override Integer enclosing() {\n rest.put("http://payments/items", null);\n return rest.postForObject("http://payments/items", new Item(), Integer.class);\n } }'
            )
            (java / "Item.java").write_text("public record Item(String name) {}")
            spec = {
                "openapi": "3.0.3",
                "info": {"title": "Items", "version": "1"},
                "paths": {
                    "/items": {
                        method: {
                            "requestBody": {
                                "required": True,
                                "content": {"application/json": {"schema": {"type": "integer"}}},
                            },
                            "responses": {
                                "200": {
                                    "description": "OK",
                                    "content": {
                                        "application/json": {"schema": {"type": "integer"}}
                                    },
                                }
                            },
                        }
                        for method in ["post", "put"]
                    }
                },
            }
            (target / "payments/openapi.json").write_text(json.dumps(spec))
            facts = await rest_facts(target)
            for operation in facts.operations:
                if operation.file.endswith(("Feign.java", "Quarkus.java")):
                    self.assertIsNone(operation.request_present)
                elif operation.call_name == "postForObject":
                    self.assertEqual(operation.request_type, "Item")
                    self.assertEqual(operation.response_type, "java.lang.Integer")
                    self.assertIsNone(operation.request_media)
                elif operation.call_name == "put":
                    self.assertFalse(operation.request_present)
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            self.assertEqual(len(result.violations), 1, [v.issue for v in result.violations])
            self.assertIn("requires a request body for PUT", result.violations[0].issue)
            self.assertTrue(any("media selection" in c.detail for c in result.coverage))
            self.assertEqual(list(target.rglob("*.class")), [])
