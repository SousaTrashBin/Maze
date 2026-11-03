"""Local Kubernetes declarations stay scoped and never imply application calls."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from orchestrator.core.discovery.deployment_selection import deployment_selections
from orchestrator.core.discovery.kubernetes import read_kubernetes


class KubernetesTests(unittest.TestCase):
    def test_list_documents_and_base64_secrets_are_bounded_and_private(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "pod.yaml").write_text("""apiVersion: v1
kind: List
items:
  - apiVersion: v1
    kind: Secret
    metadata: {name: credentials}
    data: {TOKEN: cHJpdmF0ZQ==}
  - apiVersion: v1
    kind: Pod
    metadata: {name: api}
    spec:
      containers:
        - name: api
          image: example/api
          envFrom:
            - secretRef: {name: credentials}
""")
            inventory = read_kubernetes(root)
            self.assertEqual(dict(inventory.workloads[0].environment)["TOKEN"], "private")
            self.assertNotIn("private", repr(inventory))

    def test_changed_inputs_are_rejected(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.manifests(root)
            scenarios = deployment_selections(root)
            path = root / "application.yaml"
            path.write_text(path.read_text() + "\n# changed\n")
            with self.assertRaisesRegex(ValueError, "changed"):
                read_kubernetes(root, scenarios=scenarios)

    def test_missing_envfrom_obscures_lower_values_but_inline_values_survive(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.manifests(root)
            path = root / "application.yaml"
            path.write_text(
                path.read_text().replace(
                    "secretRef: {name: credentials}", "configMapRef: {name: absent}"
                )
            )
            workload = read_kubernetes(root).workloads[0]
            values = dict(workload.environment)
            self.assertIsNone(values["SPRING_PROFILES_ACTIVE"])
            self.assertEqual(values["ORDER"], "inline")
            self.assertIn("configuration_missing", workload.limits)

    def test_externalname_does_not_bind_a_local_selector(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.manifests(root)
            path = root / "application.yaml"
            path.write_text(
                path.read_text().replace(
                    "  selector: {app: api}",
                    "  type: ExternalName\n  externalName: external.example\n  selector: {app: api}",
                )
            )
            service = read_kubernetes(root).services[0]
            self.assertFalse(service.targets)
            self.assertIn("external_service", service.limits)

    def manifests(self, directory, namespace="demo"):
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "application.yaml").write_text(f"""apiVersion: v1
kind: ConfigMap
metadata: {{name: settings, namespace: {namespace}}}
data: {{SPRING_PROFILES_ACTIVE: docker, ORDER: from-map}}
---
apiVersion: v1
kind: Secret
metadata: {{name: credentials, namespace: {namespace}}}
stringData: {{TOKEN: private-secret}}
---
apiVersion: apps/v1
kind: Deployment
metadata: {{name: api, namespace: {namespace}}}
spec:
  template:
    metadata:
      labels: {{app: api}}
    spec:
      containers:
        - name: api
          image: example/api
          envFrom:
            - configMapRef: {{name: settings}}
            - secretRef: {{name: credentials}}
          env:
            - {{name: ORDER, value: inline}}
            - name: MISSING
              valueFrom:
                configMapKeyRef: {{name: absent, key: key}}
---
apiVersion: v1
kind: Service
metadata: {{name: api, namespace: {namespace}}}
spec:
  selector: {{app: api}}
  ports: [{{port: 80, targetPort: 8080}}]
""")

    def test_environment_refs_and_selectors_have_local_provenance(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.manifests(root)
            inventory = read_kubernetes(root)
            workload = inventory.workloads[0]
            values = dict(workload.environment)
            self.assertEqual(values["SPRING_PROFILES_ACTIVE"], "docker")
            self.assertEqual(values["ORDER"], "inline")
            self.assertEqual(values["TOKEN"], "private-secret")
            self.assertIsNone(values["MISSING"])
            self.assertIn("configuration_missing", workload.limits)
            service = inventory.services[0]
            self.assertEqual(service.targets, (workload.id,))
            self.assertEqual(service.namespace, "demo")
            self.assertIn("api.demo.svc", service.aliases)
            self.assertNotIn("api.demo.svc.cluster.local", service.aliases)
            self.assertTrue(all(i.path == "application.yaml" for i in workload.inputs))
            self.assertNotIn("private-secret", repr(workload))

    def test_directories_and_namespaces_do_not_cross_bind(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.manifests(root / "dev", "dev")
            self.manifests(root / "prod", "prod")
            inventory = read_kubernetes(root)
            self.assertEqual(len(inventory.services), 2)
            by_id = {w.id: w for w in inventory.workloads}
            for service in inventory.services:
                self.assertTrue(
                    all(by_id[t].scenario_id == service.scenario_id for t in service.targets)
                )
                self.assertTrue(
                    all(by_id[t].namespace == service.namespace for t in service.targets)
                )

    def test_same_directory_different_namespace_does_not_match(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.manifests(root)
            path = root / "application.yaml"
            path.write_text(
                path.read_text().replace(
                    "metadata: {name: api, namespace: demo}\nspec:\n  selector",
                    "metadata: {name: api, namespace: other}\nspec:\n  selector",
                )
            )
            service = read_kubernetes(root).services[0]
            self.assertFalse(service.targets)
            self.assertIn("selector_unresolved", service.limits)

    def test_duplicate_resources_do_not_choose_a_configuration_winner(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.manifests(root)
            (root / "duplicate.yaml").write_text(
                "apiVersion: v1\nkind: ConfigMap\nmetadata: {name: settings, namespace: demo}\ndata: {SPRING_PROFILES_ACTIVE: wrong}\n"
            )
            workload = read_kubernetes(root).workloads[0]
            self.assertNotEqual(dict(workload.environment).get("SPRING_PROFILES_ACTIVE"), "wrong")
            self.assertIn("configuration_ambiguous", workload.limits)
