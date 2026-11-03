"""Ingress context preserves declared backends without assuming controller rewrites."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from orchestrator.core.discovery.kubernetes import read_kubernetes


class KubernetesIngressTests(unittest.TestCase):
    def test_declared_nginx_controller_recovers_bounded_capture_rewrite(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            (root / "class.yaml").write_text(
                "apiVersion: networking.k8s.io/v1\nkind: IngressClass\nmetadata: {name: public-nginx}\nspec: {controller: k8s.io/ingress-nginx}\n"
            )
            path = root / "routes.yaml"
            text = path.read_text().replace(
                "metadata: {name: public, namespace: demo}",
                'metadata:\n  name: public\n  namespace: demo\n  annotations: {nginx.ingress.kubernetes.io/rewrite-target: /$2, nginx.ingress.kubernetes.io/use-regex: "true"}',
            )
            text = (
                text.replace("  rules:", "  ingressClassName: public-nginx\n  rules:")
                .replace("path: /api", "path: /api(/|$)(.*)")
                .replace("pathType: Prefix", "pathType: ImplementationSpecific")
            )
            path.write_text(text)
            route = read_kubernetes(root).ingresses[0]
            self.assertEqual(route.public_prefix, "/api")
            self.assertEqual(route.match, "insensitive_prefix")
            self.assertEqual(route.rewrites[0].kind, "strip_prefix_ci")
            self.assertNotIn("ingress_annotations_unmodeled", route.limits)
            self.assertNotIn("ingress_path_unsupported", route.limits)
            for unsupported in ("/pre$2", "/$1", "http://other"):
                with self.subTest(target=unsupported):
                    path.write_text(
                        text.replace("rewrite-target: /$2", "rewrite-target: " + unsupported)
                    )
                    self.assertIn(
                        "ingress_rewrite_unsupported", read_kubernetes(root).ingresses[0].limits
                    )
            path.write_text(text)
            (root / "another.yaml").write_text(
                text.split("---", 1)[1].replace("name: public", "name: another")
            )
            self.assertTrue(
                all(
                    "ingress_host_routing_ambiguous" in r.limits
                    for r in read_kubernetes(root).ingresses
                )
            )

    def test_default_backend_keeps_an_explicit_fallback_identity(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            path = root / "routes.yaml"
            text = path.read_text().split("  rules:", 1)[0]
            path.write_text(text + "  defaultBackend: {service: {name: api, port: {number: 80}}}\n")
            route = read_kubernetes(root).ingresses[0]
            self.assertTrue(route.default_backend)
            self.assertIsNone(route.path)
            self.assertEqual(route.resolved_port, 80)

    def test_duplicate_service_names_are_not_arbitrarily_selected(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            (root / "duplicate.yaml").write_text(
                "apiVersion: v1\nkind: Service\nmetadata: {name: api, namespace: demo}\nspec: {ports: [{port: 8080}]}\n"
            )
            route = read_kubernetes(root).ingresses[0]
            self.assertIsNone(route.resolved_port)
            self.assertIn("ingress_service_ambiguous", route.limits)

    def fixture(self, root):
        (root / "routes.yaml").write_text("""apiVersion: v1
kind: Service
metadata: {name: api, namespace: demo}
spec:
  selector: {app: api}
  ports: [{name: web, port: 80, targetPort: 8080}]
---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata: {name: public, namespace: demo}
spec:
  rules:
    - host: api.example.test
      http:
        paths:
          - path: /api
            pathType: Prefix
            backend:
              service: {name: api, port: {name: web}}
""")

    def test_named_backend_resolves_the_service_port_in_its_namespace(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            route = read_kubernetes(root).ingresses[0]
            self.assertEqual(route.service, "api")
            self.assertEqual(route.service_port, "web")
            self.assertEqual(route.resolved_port, 80)
            self.assertEqual(route.path, "/api")
            self.assertEqual(route.path_type, "Prefix")

    def test_backend_names_do_not_cross_namespaces(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            path = root / "routes.yaml"
            path.write_text(
                path.read_text().replace(
                    "name: api, namespace: demo", "name: api, namespace: other"
                )
            )
            route = read_kubernetes(root).ingresses[0]
            self.assertIsNone(route.resolved_port)
            self.assertIn("ingress_service_missing", route.limits)

    def test_rewrite_annotations_are_not_silently_applied(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            path = root / "routes.yaml"
            path.write_text(
                path.read_text().replace(
                    "metadata: {name: public, namespace: demo}",
                    "metadata:\n  name: public\n  namespace: demo\n  annotations: {nginx.ingress.kubernetes.io/rewrite-target: /private}",
                )
            )
            route = read_kubernetes(root).ingresses[0]
            self.assertEqual(route.path, "/api")
            self.assertIn("ingress_annotations_unmodeled", route.limits)

    def test_implementation_specific_paths_are_not_claimed_supported(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            path = root / "routes.yaml"
            path.write_text(
                path.read_text().replace("pathType: Prefix", "pathType: ImplementationSpecific")
            )
            self.assertIn("ingress_path_unsupported", read_kubernetes(root).ingresses[0].limits)
