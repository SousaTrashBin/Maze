"""Benchmark regressions: MVC forms, binary JAX-RS bodies and media constants."""

import json
import os
import unittest
from unittest.mock import patch

from orchestrator.core.analysis.cache import extraction_scope
from orchestrator.logical_analysis.contracts.api_versioning import ApiVersioningValidator
from orchestrator.logical_analysis.contracts.json_validation import JsonSchemaValidator
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support.applications import microservices
from tests.support.environment import tool_environment


class HttpBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_mvc_views_and_form_support_parameters_are_not_rest_json_bodies(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            (target / "orders/src/main/java/Views.java").write_text("""
                @Controller class Views {
                    @GetMapping("/form") String form(Model model) { return "form"; }
                    @PostMapping("/form") String submit(@Valid Item item, BindingResult errors) { return "form"; }
                    @GetMapping("/resources") public @ResponseBody Item resources() { return null; }
                    @PostMapping("/api/v1/items") @ResponseBody Item create(@RequestBody Item item, Errors errors) { return item; }
                }
            """)
            version = await ApiVersioningValidator().validate(target)
            findings = [v for v in version.warnings if v.file.endswith("Views.java")]
            self.assertEqual(len(findings), 1)
            self.assertIn("/resources", findings[0].issue)
            validation = await JsonSchemaValidator().validate(target)
            self.assertEqual(len(validation.warnings), 1)
            self.assertIn("'item'", validation.warnings[0].issue)

    async def test_jaxrs_media_constants_binary_inputs_and_qualified_validation(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            (target / "orders/src/main/java/Bodies.java").write_text("""
                import jakarta.ws.rs.core.MediaType;
                @Path("/parse") class Bodies {
                    @POST @Path("/text") @Consumes({"application/pdf", "application/vnd.oasis.opendocument.text"}) @Produces(MediaType.TEXT_PLAIN)
                    String text(java.io.InputStream stream) { return "text"; }
                    @GET @Path("/hello") @Produces(MediaType.TEXT_PLAIN)
                    String hello() { return "hello"; }
                    @POST @Path("/api/v1/safe") @Consumes(MediaType.APPLICATION_JSON)
                    Item safe(@jakarta.validation.Valid Item body) { return body; }
                    @POST @Path("/api/v1/unsafe") @Consumes(MediaType.APPLICATION_JSON)
                    Item unsafe(Item body) { return body; }
                    @POST @Path("/api/v1/unknown") @Consumes(CUSTOM)
                    Item unknown(Item body) { return body; }
                    @GET @Produces("application/vnd.shop.v2+json")
                    Item versioned() { return null; }
                }
            """)
            version = await ApiVersioningValidator().validate(target)
            findings = [v for v in version.warnings if v.file.endswith("Bodies.java")]
            self.assertEqual(len(findings), 2)
            self.assertTrue(any("/parse/text" in v.issue for v in findings))
            self.assertTrue(any("/parse/hello" in v.issue for v in findings))
            validation = await JsonSchemaValidator().validate(target)
            self.assertEqual(len(validation.warnings), 1)
            self.assertEqual(len(validation.coverage), 1)
            self.assertIn("media type", validation.coverage[0].detail)

    async def test_payload_facts_survive_preparation_and_reject_invalid_ownership(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            prepared = await prepare(target)
            self.assertTrue(prepared.model.rest.payloads)
            artifact = target.parent / "payloads.json"
            prepared.save(artifact)
            restored = PreparedAnalysis.load(artifact, target)
            self.assertEqual(restored.model.rest.payloads, prepared.model.rest.payloads)
            with extraction_scope(restored.validator_cache()):
                report = await JsonSchemaValidator().validate(target)
            self.assertFalse(report.errors)
            for invalid in ({"service": "other"}, {"validated": 1}):
                data = prepared.to_dict()
                data["java_payloads"][0].update(invalid)
                artifact.write_text(json.dumps(data))
                with self.assertRaises(ValueError):
                    PreparedAnalysis.load(artifact, target)
