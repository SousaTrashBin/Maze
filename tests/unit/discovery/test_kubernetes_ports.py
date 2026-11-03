"""Service port context follows declared ports without guessing application calls."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from orchestrator.core.discovery.kubernetes import read_kubernetes


class KubernetesPortTests(unittest.TestCase):
    def test_default_target_port_is_the_service_port(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            path = root / "pods.yaml"
            path.write_text(path.read_text().replace("port: 80, targetPort: http", "port: 8080"))
            binding = read_kubernetes(root).services[0].ports[0]
            self.assertEqual(binding.target_port, 8080)
            self.assertEqual(binding.targets[0].port, 8080)

    def test_headless_service_does_not_apply_target_port_translation(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            path = root / "pods.yaml"
            path.write_text(
                path.read_text().replace(
                    "  selector: {app: api}", "  clusterIP: None\n  selector: {app: api}"
                )
            )
            service = read_kubernetes(root).services[0]
            self.assertFalse(service.ports[0].targets)
            self.assertIn("headless_service", service.limits)

    def test_duplicate_container_identity_is_rejected(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            path = root / "pods.yaml"
            path.write_text(path.read_text().replace("name: sidecar", "name: api"))
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                read_kubernetes(root)

    def test_invalid_port_shapes_remain_unavailable(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            path = root / "pods.yaml"
            path.write_text(
                path.read_text().replace(
                    "port: 80, targetPort: http", "port: false, targetPort: http"
                )
            )
            binding = read_kubernetes(root).services[0].ports[0]
            self.assertIsNone(binding.port)
            self.assertFalse(binding.targets)
            self.assertIn("service_ports_unsupported", binding.limits)

    def fixture(self, root, target="http", other_port=9090):
        (root / "pods.yaml").write_text(f"""apiVersion: apps/v1
kind: Deployment
metadata: {{name: api}}
spec:
  template:
    metadata:
      labels: {{app: api}}
    spec:
      containers:
        - name: api
          image: example/api
          ports: [{{name: http, containerPort: 8080}}]
        - name: sidecar
          image: example/sidecar
          ports: [{{name: metrics, containerPort: {other_port}}}]
---
apiVersion: v1
kind: Service
metadata: {{name: api}}
spec:
  selector: {{app: api}}
  ports: [{{port: 80, targetPort: {target}}}]
""")

    def test_named_port_selects_the_declared_container(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            inventory = read_kubernetes(root)
            binding = inventory.services[0].ports[0]
            self.assertEqual(binding.port, 80)
            self.assertEqual(binding.protocol, "TCP")
            self.assertEqual(binding.target_port, "http")
            self.assertEqual(len(binding.targets), 1)
            self.assertEqual(binding.targets[0].port, 8080)
            self.assertTrue(binding.targets[0].workload_id.endswith("/api"))
            self.assertNotIn("service_ports_unresolved", inventory.services[0].limits)

    def test_numeric_ports_remain_ambiguous_when_multiple_containers_declare_them(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root, target=8080, other_port=8080)
            binding = read_kubernetes(root).services[0].ports[0]
            self.assertFalse(binding.targets)
            self.assertIn("target_port_ambiguous", binding.limits)

    def test_undeclared_numeric_port_is_not_an_inferred_listener(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root, target=9000)
            binding = read_kubernetes(root).services[0].ports[0]
            self.assertFalse(binding.targets)
            self.assertIn("target_port_unresolved", binding.limits)

    def test_protocol_differences_do_not_cross_bind(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            path = root / "pods.yaml"
            path.write_text(
                path.read_text().replace(
                    "port: 80, targetPort: http", "port: 80, targetPort: http, protocol: UDP"
                )
            )
            binding = read_kubernetes(root).services[0].ports[0]
            self.assertFalse(binding.targets)
            self.assertIn("target_port_unresolved", binding.limits)
