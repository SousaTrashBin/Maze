"""Mounted Kubernetes configuration remains local, scoped and redacted."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from orchestrator.core.discovery.kubernetes import read_kubernetes


class KubernetesMountTests(unittest.TestCase):
    def test_host_path_contents_are_never_loaded(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "external-secret").write_text("host-file-sensitive-value")
            (root / "pod.yaml").write_text(f"""apiVersion: v1
kind: Pod
metadata: {{name: api}}
spec:
  volumes: [{{name: host, hostPath: {{path: {root / "external-secret"}}}}}]
  containers:
    - name: api
      image: example/api
      volumeMounts: [{{name: host, mountPath: /etc/config}}]
""")
            mount = read_kubernetes(root).workloads[0].mounts[0]
            self.assertIsNone(mount.content)
            self.assertIn("configuration_volume_unsupported", mount.limits)

    def test_overlapping_mounts_do_not_choose_a_winner(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            path = root / "app.yaml"
            path.write_text(
                path.read_text().replace(
                    "{name: secrets, mountPath: /run/secrets}",
                    "{name: secrets, mountPath: /etc/settings, subPath: password}",
                )
            )
            # One mount projects a directory beneath the other mount's file path.
            mounts = read_kubernetes(root).workloads[0].mounts
            self.assertTrue(all(m.content is None for m in mounts))
            self.assertTrue(all("configuration_mount_ambiguous" in m.limits for m in mounts))

    def fixture(self, root, subpath=""):
        (root / "app.yaml").write_text("""apiVersion: v1
kind: ConfigMap
metadata: {name: settings}
data:
  application.properties: "spring.profiles.active=docker"
---
apiVersion: v1
kind: Secret
metadata: {name: credentials}
stringData: {password: private-password-value}
---
apiVersion: v1
kind: Pod
metadata: {name: api}
spec:
  volumes:
    - name: config
      configMap:
        name: settings
        items: [{key: application.properties, path: app.properties}]
    - name: secrets
      secret: {secretName: credentials}
  containers:
    - name: api
      image: example/api
      volumeMounts:
        - {name: config, mountPath: /etc/settings}
        - {name: secrets, mountPath: /run/secrets}
""")
        if subpath:
            path = root / "app.yaml"
            path.write_text(
                path.read_text().replace(
                    "mountPath: /etc/settings}",
                    f"mountPath: /etc/app.properties, subPath: {subpath}}}",
                )
            )

    def test_mounted_files_keep_original_keys_and_private_contents(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            workload = read_kubernetes(root).workloads[0]
            files = {m.path: m for m in workload.mounts}
            self.assertEqual(files["/etc/settings/app.properties"].key, "application.properties")
            self.assertEqual(
                files["/etc/settings/app.properties"].content, "spring.profiles.active=docker"
            )
            self.assertEqual(files["/run/secrets/password"].content, "private-password-value")
            self.assertNotIn("private-password-value", repr(workload))

    def test_subpath_selects_a_file_instead_of_inventing_a_directory(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root, "app.properties")
            mounts = read_kubernetes(root).workloads[0].mounts
            self.assertEqual(mounts[0].path, "/etc/app.properties")
            self.assertEqual(mounts[0].key, "application.properties")

    def test_missing_resources_and_keys_remain_unknown(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            path = root / "app.yaml"
            path.write_text(path.read_text().replace("key: application.properties", "key: absent"))
            mount = read_kubernetes(root).workloads[0].mounts[0]
            self.assertIsNone(mount.content)
            self.assertIn("configuration_key_missing", mount.limits)

    def test_host_paths_and_escaping_item_paths_are_not_read(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            path = root / "app.yaml"
            path.write_text(path.read_text().replace("path: app.properties", "path: ../escape"))
            mount = read_kubernetes(root).workloads[0].mounts[0]
            self.assertIsNone(mount.content)
            self.assertIn("configuration_path_unsupported", mount.limits)
