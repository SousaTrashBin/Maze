"""Literal local imports preserve framework precedence and transitive identities."""

import json
import tempfile
import unittest
from pathlib import Path

from orchestrator.core.discovery.config import selected_config
from orchestrator.core.discovery.deployment import load_context


class ConfigImportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.resources = self.root / "src/main/resources"
        self.resources.mkdir(parents=True)
        (self.root / "pom.xml").write_text("<project><artifactId>api</artifactId></project>")
        self.application = self.resources / "application.properties"
        self.application.write_text(
            "server.servlet.context-path=/base\nspring.config.import=classpath:routes.properties\n"
        )
        self.routes = self.resources / "routes.properties"
        self.routes.write_text("server.servlet.context-path=/imported\n")
        self.manifest = self.root / "context.json"
        self.manifest.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "name": "fixture",
                    "sources": ["pom.xml"],
                    "routes": [],
                    "services": [
                        {
                            "root": ".",
                            "framework": "spring",
                            "profile": "prod",
                            "config_files": ["src/main/resources/application.properties"],
                            "environment": {},
                        }
                    ],
                }
            )
        )

    def test_import_overrides_importer_and_is_fingerprinted(self):
        context = load_context(self.root, self.manifest)
        config = selected_config(context, context.services[0])
        self.assertEqual(config["server.servlet.context-path"], "/imported")
        self.assertNotIn("maze.unsupported-config", config)
        self.assertIn("src/main/resources/routes.properties", {i.path for i in context.inputs})
        self.routes.write_text("server.servlet.context-path=/changed\n")
        self.assertNotEqual(load_context(self.root, self.manifest).fingerprint, context.fingerprint)

    def test_profile_variant_and_optional_missing_import(self):
        self.application.write_text(
            "spring.config.import=optional:classpath:absent.properties,classpath:routes.properties\n"
        )
        (self.resources / "routes-prod.properties").write_text(
            "server.servlet.context-path=/profile\n"
        )
        context = load_context(self.root, self.manifest)
        config = selected_config(context, context.services[0])
        self.assertEqual(config["server.servlet.context-path"], "/profile")
        self.assertNotIn("maze.unsupported-config", config)

    def test_remote_missing_cycle_and_traversal_remain_unknown(self):
        for imported in (
            "https://example.invalid/routes.properties",
            "classpath:absent.properties",
            "classpath:../../outside.properties",
            "classpath:application.properties",
        ):
            with self.subTest(imported=imported):
                self.application.write_text("spring.config.import=" + imported + "\n")
                context = load_context(self.root, self.manifest)
                self.assertIn(
                    "maze.unsupported-config", selected_config(context, context.services[0])
                )
