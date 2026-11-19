"""Benchmark regressions: MVC forms, binary JAX-RS bodies and media constants."""

import os
import unittest
from unittest.mock import patch

from orchestrator.logical_analysis.contracts.api_versioning import ApiVersioningValidator
from orchestrator.logical_analysis.contracts.json_validation import JsonSchemaValidator
from tests.support.applications import microservices
from tests.support.environment import tool_environment
from tests.support.ingestion import captured_model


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
            version = await ApiVersioningValidator().validate(await captured_model(target))
            findings = [v for v in version.warnings if v.file.endswith("Views.java")]
            self.assertEqual(len(findings), 1)
            self.assertIn("/resources", findings[0].issue)
            validation = await JsonSchemaValidator().validate(await captured_model(target))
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
            version = await ApiVersioningValidator().validate(await captured_model(target))
            findings = [v for v in version.warnings if v.file.endswith("Bodies.java")]
            self.assertEqual(len(findings), 2)
            self.assertTrue(any("/parse/text" in v.issue for v in findings))
            self.assertTrue(any("/parse/hello" in v.issue for v in findings))
            validation = await JsonSchemaValidator().validate(await captured_model(target))
            self.assertEqual(len(validation.warnings), 1)
            self.assertEqual(len(validation.coverage), 1)
            self.assertIn("media type", validation.coverage[0].detail)

    async def test_payload_facts_are_retained_after_ingestion(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            model = await captured_model(target)
            self.assertTrue(model.rest.payloads)
            with patch(
                "orchestrator.core.java.extraction.run_tool_batch",
                side_effect=AssertionError("Must reuse captured facts"),
            ):
                report = await JsonSchemaValidator().validate(model)
            self.assertFalse(report.errors)

    async def test_manual_guards_and_dto_constraints_do_not_change_annotation_predicate(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            (target / "orders/src/main/java/ValidationBodies.java").write_text("""
                import org.springframework.web.bind.annotation.*;
                import java.util.List;
                @RestController class ValidationBodies {
                    @PostMapping("/guarded") Item guarded(@RequestBody Item body) {
                        if (body == null) throw new IllegalArgumentException();
                        return body;
                    }
                    @PostMapping("/constrained") Constrained constrained(@RequestBody Constrained body) { return body; }
                    @PostMapping("/plain") Plain plain(@RequestBody Plain body) { return body; }
                    @PostMapping("/ids") List<String> ids(@RequestBody List<String> body) { return body; }
                    @PostMapping("/valid") Plain valid(@RequestBody @jakarta.validation.Valid Plain body) { return body; }
                }
                class Constrained { @jakarta.validation.constraints.NotNull public String name; }
                class Plain { public String name; }
            """)
            result = await JsonSchemaValidator().validate(await captured_model(target))
            found = [v for v in result.violations if v.file.endswith("ValidationBodies.java")]
            self.assertEqual(len(found), 4)
            self.assertTrue(all("no declared @Valid/@Validated" in v.issue for v in found))
            scalar = [
                v for v in found if any(e.label == "Body kind" for e in v.presentation.entities)
            ]
            # The List<String> body keeps element/size guidance as information, not a warning.
            self.assertEqual([v.severity.value for v in scalar], ["INFO"])
            self.assertEqual(len([v for v in result.warnings if v in found]), 3)
            self.assertIn("manual guards", " ".join(result.notes))
