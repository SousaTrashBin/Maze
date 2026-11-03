"""Deployment fields resolve hermetically and aliases remain scoped to networks."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.discovery.compose import read_compose
from orchestrator.core.discovery.deployment import DeploymentContext
from orchestrator.core.discovery.deployment_selection import deployment_selections
from orchestrator.core.discovery.resolution import ServiceResolver
from orchestrator.core.discovery.services import Service, service_aliases


class DeploymentInterpolationTests(unittest.TestCase):
    def test_unowned_peer_with_same_network_alias_remains_ambiguous(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for name in ("caller", "target"):
                (root / name).mkdir()
            (root / "compose.yaml").write_text("""services:
  caller: {build: ./caller}
  target: {build: ./target, networks: {default: {aliases: [backend]}}}
  external: {image: external, networks: {default: {aliases: [backend]}}}
""")
            cache = ExtractionCache(
                root,
                deployment_context=DeploymentContext(
                    root, "test", "", (), (), (), ("compose.yaml",), ()
                ),
            )
            services = (Service("caller", "caller"), Service("target", "target"))
            resolver = ServiceResolver(
                {"caller": {}, "target": {}},
                service_aliases(root, services, cache=cache),
                cache=cache,
            )
            self.assertIsNone(resolver.resolve("caller", "http://backend/items"))

    def test_alias_on_an_unshared_network_cannot_use_another_shared_network(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for name in ("caller", "target"):
                (root / name).mkdir()
            (root / "compose.yaml").write_text("""services:
  caller: {build: ./caller, networks: [front]}
  target: {build: ./target, networks: {front: {}, private: {aliases: [hidden]}}}
networks: {front: {}, private: {}}
""")
            cache = ExtractionCache(
                root,
                deployment_context=DeploymentContext(
                    root, "test", "", (), (), (), ("compose.yaml",), ()
                ),
            )
            services = (Service("caller", "caller"), Service("target", "target"))
            resolver = ServiceResolver(
                {"caller": {}, "target": {}},
                service_aliases(root, services, cache=cache),
                cache=cache,
            )
            self.assertEqual(resolver.resolve("caller", "http://target/items"), "target")
            self.assertIsNone(resolver.resolve("caller", "http://hidden/items"))

    def test_unknown_build_context_never_becomes_repository_root(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "compose.yaml").write_text("services: {api: {build: {context: '${UNKNOWN}'}}}")
            service = read_compose(root).services[0]
            self.assertIsNone(service.root)
            self.assertIn("api.build.context", service.deployment_limits)

    def test_deployment_paths_images_and_network_aliases_use_project_dotenv(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "api").mkdir()
            (root / "data").mkdir()
            (root / ".env").write_text(
                "CONTEXT=./api\nIMAGE=example/api:1\nDATA=./data\nALIAS=backend\n"
            )
            (root / "compose.yaml").write_text("""services:
  api:
    build: ${CONTEXT}
    image: ${IMAGE}
    volumes: ["${DATA}:/data"]
    networks:
      app:
        aliases: ["${ALIAS}"]
networks: {app: {}}
""")
            service = read_compose(root).services[0]
            self.assertEqual(service.root, "api")
            self.assertEqual(service.volumes[0].source, "./data")
            self.assertIn("backend", service.networks[0].aliases)
            self.assertIn(".env", service.inputs)
            before = deployment_selections(root)[0]
            (root / ".env").write_text(
                (root / ".env").read_text().replace("ALIAS=backend", "ALIAS=renamed")
            )
            after = deployment_selections(root)[0]
            self.assertEqual(before.id, after.id)
            self.assertNotEqual(before.fingerprint, after.fingerprint)

    def test_same_alias_on_disjoint_networks_is_resolved_from_the_caller(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for name in ("caller", "one", "two"):
                (root / name).mkdir()
            (root / "compose.yaml").write_text("""services:
  caller: {build: ./caller, networks: [front]}
  first: {build: ./one, networks: {front: {aliases: [backend]}}}
  second: {build: ./two, networks: {back: {aliases: [backend]}}}
networks: {front: {}, back: {}}
""")
            cache = ExtractionCache(
                root,
                deployment_context=DeploymentContext(
                    root, "test", "", (), (), (), ("compose.yaml",), ()
                ),
            )
            services = tuple(Service(name, name) for name in ("caller", "one", "two"))
            aliases = service_aliases(root, services, cache=cache)
            resolver = ServiceResolver({s.name: {} for s in services}, aliases, cache=cache)
            self.assertEqual(resolver.resolve("caller", "http://backend/items"), "one")
            self.assertIsNone(resolver.resolve("caller", "http://second/items"))
            self.assertEqual(resolver.resolve("two", "http://backend/items"), "two")

    def test_unknown_network_is_not_replaced_by_default_network(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for name in ("caller", "api"):
                (root / name).mkdir()
            (root / "compose.yaml").write_text(
                'services: {caller: {build: ./caller, networks: ["${MISSING}"]}, api: {build: ./api}}'
            )
            cache = ExtractionCache(
                root,
                deployment_context=DeploymentContext(
                    root, "test", "", (), (), (), ("compose.yaml",), ()
                ),
            )
            services = (Service("caller", "caller"), Service("api", "api"))
            resolver = ServiceResolver(
                {"caller": {}, "api": {}}, service_aliases(root, services, cache=cache), cache=cache
            )
            self.assertIsNone(resolver.resolve("caller", "http://api/items"))
            self.assertTrue(read_compose(root, cache=cache).services[0].network_limits)
