"""Unknown sources and dependencies stay local to the properties they can affect."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from orchestrator.core.discovery.config import selected_config
from orchestrator.core.discovery.deployment import DeploymentContext, ServiceContext
from orchestrator.core.discovery.resolution import ServiceResolver


class PropertyResolutionTests(unittest.TestCase):
    def test_unknown_import_keeps_explicit_environment_and_literal_destinations(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            path = root / "src/main/resources/application.properties"
            path.parent.mkdir(parents=True)
            path.write_text(
                "spring.config.import=optional:configserver:http://config:8888\npeer.url=http://wrong\nserver.servlet.context-path=/unsafe\n"
            )
            service = ServiceContext(
                ".",
                "spring",
                "docker",
                (path.relative_to(root).as_posix(),),
                (("PEER_URL", "http://peer"),),
            )
            context = DeploymentContext(root, "test", "", (), (service,), ())
            config = selected_config(context, service)
            resolver = ServiceResolver({"caller": config, "peer": {}})
            self.assertEqual(resolver.resolve("caller", "http://peer"), "peer")
            self.assertEqual(resolver.resolve("caller", "${peer.url}"), "peer")
            self.assertIn("${", config["server.servlet.context-path"])
            from orchestrator.core.discovery.property_resolution import property_value

            self.assertIn("${", property_value(config, "spring.mvc.servlet.path"))

    def test_dependencies_and_cycles_have_redacted_typed_results(self):
        from orchestrator.core.discovery.property_resolution import resolve_properties

        result = resolve_properties(
            {
                "base": "private-value",
                "url": "https://${base}/items",
                "a": "${b}",
                "b": "${a}",
                "missing": "${absent}",
                "fallback": "${absent:ok}",
            }
        )
        by_key = {p.key: p for p in result.properties}
        self.assertEqual(by_key["url"].value, "https://private-value/items")
        self.assertEqual(by_key["url"].dependencies, ("base",))
        self.assertIsNone(by_key["a"].value)
        self.assertIsNone(by_key["missing"].value)
        self.assertEqual(by_key["fallback"].value, "ok")
        self.assertNotIn("private-value", repr(result))
