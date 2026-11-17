"""Real source declarations qualify UI routes independently of JSON serializer facts."""

import os
import unittest
from unittest.mock import patch

from orchestrator.core.discovery.services import discover_services
from orchestrator.core.java.extraction import extract_java
from orchestrator.logical_analysis.contracts.api_versioning import ApiVersioningValidator
from tests.support.applications import microservices
from tests.support.environment import tool_environment
from tests.support.ingestion import captured_model


class DeclaredMediaTests(unittest.IsolatedAsyncioTestCase):
    async def test_html_routes_and_json_controls_through_ingestion(self):
        sources = {
            "Html": '@Path("/") class Html { @GET @Produces(MediaType.TEXT_HTML) public Object get() { return null; } }',
            "Head": '@Path("/head") @Produces("text/html;charset=UTF-8") class Head { @HEAD public Object get() { return null; } }',
            "Post": '@Path("/post") class Post { @POST @Produces("text/html") public Object get() { return null; } }',
            "Mixed": '@Path("/mixed") class Mixed { @GET @Produces({"text/html", "application/json"}) public Object get() { return null; } }',
            "Env": '@Path("/env.js") class Env { @GET @Produces(MediaType.APPLICATION_JSON) public String get() { return "window.CONFIG={}"; } }',
            "Unknown": '@Path("/unknown") class Unknown { @GET public Object get() { return null; } }',
            "Override": '@Path("/override") @Produces("text/html") class Override { @GET @Produces("application/json") public String get() { return "{}"; } }',
            "Fake": '@Path("/fake") class Fake { static class MediaType { static final String TEXT_HTML="application/json"; } @GET @Produces(MediaType.TEXT_HTML) public Object get() { return null; } }',
        }
        with microservices() as root, patch.dict(os.environ, tool_environment()):
            directory = root / "orders/src/main/java"
            for name, source in sources.items():
                (directory / f"{name}.java").write_text(
                    "import jakarta.ws.rs.Path; import jakarta.ws.rs.GET; import jakarta.ws.rs.HEAD; import jakarta.ws.rs.POST; import jakarta.ws.rs.Produces; import jakarta.ws.rs.core.MediaType;\n"
                    + source
                )
            java = await extract_java(root, discover_services(root))
            endpoints = {e.file.rsplit("/", 1)[-1]: e for e in java.endpoints}
            self.assertEqual(endpoints["Html.java"].declared_media, ("text/html",))
            self.assertIsNone(endpoints["Html.java"].response_media)
            self.assertEqual(endpoints["Env.java"].declared_media, ("application/json",))
            self.assertIsNone(endpoints["Fake.java"].declared_media)
            model = await captured_model(root)
            result = await ApiVersioningValidator().validate(model)
            warned = {v.file.rsplit("/", 1)[-1] for v in result.violations}
            self.assertEqual(
                warned & {f"{name}.java" for name in sources},
                {"Post.java", "Mixed.java", "Env.java", "Unknown.java", "Override.java"},
            )
            self.assertTrue(any(c.file.endswith("Fake.java") for c in result.coverage))
