"""Full Kubernetes variants remain separate from ordinary directory assemblies."""

import hashlib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from orchestrator.core.discovery.deployment_selection import deployment_selections
from orchestrator.core.discovery.kubernetes import read_kubernetes


def workload(name="api", image="example:v1", namespace="default"):
    return (
        "apiVersion: apps/v1\nkind: Deployment\n"
        f"metadata: {{name: {name}, namespace: {namespace}}}\n"
        "spec:\n  selector: {matchLabels: {app: api}}\n  template:\n"
        "    metadata: {labels: {app: api}}\n    spec:\n"
        f"      containers: [{{name: api, image: '{image}'}}]\n"
    )


def resource(kind="Service", name="api"):
    return f"apiVersion: v1\nkind: {kind}\nmetadata: {{name: {name}}}\n"


class KubernetesVariantTests(unittest.TestCase):
    def test_repeated_full_workloads_split_files_and_share_disjoint_fragments(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "first.yml").write_text(workload(image="example:java25"))
            (root / "second.yml").write_text(workload(image="example:native"))
            (root / "common.yml").write_text(resource("ConfigMap", "shared"))
            scenarios = deployment_selections(root)
            self.assertEqual({s.location for s in scenarios}, {"first.yml", "second.yml"})
            for scenario in scenarios:
                self.assertEqual(
                    {item.path for item in scenario.inputs}, {scenario.location, "common.yml"}
                )
                self.assertEqual(set(scenario.files), {scenario.location, "common.yml"})
                inventory = read_kubernetes(root, scenarios=(scenario,))
                self.assertEqual(len(inventory.workloads), 1)
                self.assertNotIn("workload_ambiguous", inventory.workloads[0].limits)

    def test_disjoint_workloads_and_resource_fragments_keep_directory_identity(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            directory = root / "deploy"
            directory.mkdir()
            (directory / "first.yml").write_text(workload("first"))
            (directory / "second.yml").write_text(workload("second"))
            (directory / "service.yml").write_text(resource())
            (scenario,) = deployment_selections(root)
            self.assertEqual(scenario.location, "deploy")
            self.assertEqual(
                scenario.id, "kubernetes-" + hashlib.sha256(b"deploy").hexdigest()[:12]
            )
            self.assertEqual(len(scenario.inputs), 3)

    def test_duplicate_within_one_file_remains_ambiguous_without_variant_split(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "duplicate.yml").write_text(workload() + "---\n" + workload())
            (scenario,) = deployment_selections(root)
            self.assertEqual(scenario.location, ".")
            inventory = read_kubernetes(root, scenarios=(scenario,))
            self.assertEqual(len(inventory.workloads), 2)
            self.assertTrue(all("workload_ambiguous" in w.limits for w in inventory.workloads))

    def test_container_patch_without_complete_workload_spec_is_not_a_full_variant(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "full.yml").write_text(workload())
            (root / "patch.yml").write_text(
                workload(image="example:patch").replace(
                    "  selector: {matchLabels: {app: api}}\n", ""
                )
            )
            (scenario,) = deployment_selections(root)
            self.assertEqual(scenario.location, ".")
            self.assertEqual(len(scenario.inputs), 2)

    def test_variant_id_survives_changes_and_shared_fragments_bind_each_fingerprint(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "one.yml").write_text(workload())
            (root / "two.yml").write_text(workload(image="example:v2"))
            common = root / "common.yml"
            common.write_text(resource("ConfigMap", "common") + "data: {key: before}\n")
            before = {s.location: s for s in deployment_selections(root)}
            common.write_text(common.read_text().replace("before", "after"))
            after = {s.location: s for s in deployment_selections(root)}
            self.assertEqual({s.id for s in before.values()}, {s.id for s in after.values()})
            self.assertTrue(all(before[k].fingerprint != after[k].fingerprint for k in before))
            (root / "one.yml").write_text(workload(image="example:v3"))
            changed = {s.location: s for s in deployment_selections(root)}
            self.assertEqual(after["one.yml"].id, changed["one.yml"].id)
            self.assertNotEqual(after["one.yml"].fingerprint, changed["one.yml"].fingerprint)
            self.assertEqual(after["two.yml"].fingerprint, changed["two.yml"].fingerprint)

    def test_conflicting_or_incomplete_fragments_are_excluded_with_limits(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in ("one", "two"):
                (root / (name + ".yml")).write_text(workload() + "---\n" + resource())
            (root / "conflict.yml").write_text(resource())
            (root / "partial.yml").write_text(resource("Deployment", "api"))
            (root / "shared-a.yml").write_text(resource("ConfigMap", "same"))
            (root / "shared-b.yml").write_text(resource("ConfigMap", "same"))
            scenarios = deployment_selections(root)
            self.assertEqual(len(scenarios), 2)
            for scenario in scenarios:
                self.assertEqual([i.path for i in scenario.inputs], [scenario.location])
                self.assertTrue(any("fragment" in limit.lower() for limit in scenario.limits))
                self.assertTrue(any("partial.yml" in limit for limit in scenario.limits))

    def test_frozen_shaped_platform_and_jdk_files_do_not_mix_workloads(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            directory = root / "deploy/k8s"
            directory.mkdir(parents=True)
            for file, tag in (
                ("java25-kubernetes.yml", "java25"),
                ("native-openshift.yml", "native"),
            ):
                (directory / file).write_text(
                    workload("rest-heroes", f"quay.io/example/rest-heroes:{tag}")
                    + "---\n"
                    + resource("Service", "rest-heroes")
                    + "---\n"
                    + workload("rest-fights", f"quay.io/example/rest-fights:{tag}")
                )
            scenarios = deployment_selections(root)
            self.assertEqual(len(scenarios), 2)
            for scenario in scenarios:
                inventory = read_kubernetes(root, scenarios=(scenario,))
                self.assertEqual(len(inventory.workloads), 2)
                self.assertEqual({w.file for w in inventory.workloads}, {scenario.location})
                self.assertTrue(
                    all("workload_ambiguous" not in w.limits for w in inventory.workloads)
                )
