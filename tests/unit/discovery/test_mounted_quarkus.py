"""Mounted Quarkus sources use their own ordinals, not Spring precedence."""

import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from orchestrator.core.discovery.kubernetes import read_kubernetes
from orchestrator.core.discovery.mounted_quarkus import mounted_quarkus_configuration


class MountedQuarkusTests(unittest.TestCase):
    def test_mounted_yaml_directory_with_declared_extension_and_profile(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root, 310)
            (root / "pom.xml").write_text(
                "<project><artifactId>api</artifactId><dependencies><dependency><groupId>io.quarkus</groupId><artifactId>quarkus-config-yaml</artifactId></dependency></dependencies></project>"
            )
            path = root / "quarkus.yaml"
            records = list(yaml.safe_load_all(path.read_text()))
            records[0]["stringData"] = {
                "application.yaml": 'config_ordinal: 310\nquarkus:\n  http:\n    root-path: /base\n"%prod":\n  quarkus:\n    http:\n      root-path: /yaml-profile\n'
            }
            records[1]["spec"]["containers"][0]["env"][1]["value"] = "file:/etc/settings/"
            path.write_text(yaml.safe_dump_all(records))
            workload = replace(read_kubernetes(root).workloads[0], application=".")
            result = mounted_quarkus_configuration(root, workload, profile="prod")
            self.assertEqual(dict(result.properties)["quarkus.http.root-path"], "/yaml-profile")
            self.assertIn("pom.xml", {i.path for i in result.inputs})
            (root / "pom.xml").write_text("<project><artifactId>api</artifactId></project>")
            result = mounted_quarkus_configuration(root, workload, profile="prod")
            self.assertIsNone(dict(result.properties)["quarkus.http.root-path"])
            self.assertIn("yaml_extension_unresolved", result.limits)

    def test_later_equal_ordinal_file_location_overrides_earlier_file(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root, 310)
            path = root / "quarkus.yaml"
            records = list(yaml.safe_load_all(path.read_text()))
            records[0]["stringData"]["other.properties"] = (
                "config_ordinal=310\nquarkus.http.root-path=/later\n"
            )
            records[1]["spec"]["containers"][0]["env"][1]["value"] += (
                ",file:/etc/settings/other.properties"
            )
            path.write_text(yaml.safe_dump_all(records))
            result = mounted_quarkus_configuration(
                root, read_kubernetes(root).workloads[0], profile="prod"
            )
            self.assertEqual(dict(result.properties)["quarkus.http.root-path"], "/later")

    def test_unmodeled_property_escapes_are_not_literal_values(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root, 310)
            path = root / "quarkus.yaml"
            records = list(yaml.safe_load_all(path.read_text()))
            records[0]["stringData"]["application.properties"] += "unmodeled=\\u0061\n"
            path.write_text(yaml.safe_dump_all(records))
            result = mounted_quarkus_configuration(
                root, read_kubernetes(root).workloads[0], profile="prod"
            )
            self.assertIn("properties_escape_unsupported", result.limits)

    def test_profile_file_inherits_the_base_source_ordinal(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root, 310)
            path = root / "quarkus.yaml"
            records = list(yaml.safe_load_all(path.read_text()))
            records[0]["stringData"]["application-prod.properties"] = (
                "quarkus.http.root-path=/profile\n"
            )
            path.write_text(yaml.safe_dump_all(records))
            result = mounted_quarkus_configuration(
                root, read_kubernetes(root).workloads[0], profile="prod"
            )
            self.assertEqual(dict(result.properties)["quarkus.http.root-path"], "/profile")

    def test_inline_profile_properties_override_unprofiled_properties(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root, 310)
            path = root / "quarkus.yaml"
            records = list(yaml.safe_load_all(path.read_text()))
            records[0]["stringData"]["application.properties"] += (
                "%prod.quarkus.http.root-path=/profile\n"
            )
            path.write_text(yaml.safe_dump_all(records))
            result = mounted_quarkus_configuration(
                root, read_kubernetes(root).workloads[0], profile="prod"
            )
            self.assertEqual(dict(result.properties)["quarkus.http.root-path"], "/profile")

    def test_invalid_ordinal_and_profile_parent_remain_unknown(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            workload = self.fixture(root, "not-an-ordinal")
            result = mounted_quarkus_configuration(root, workload, profile="prod")
            self.assertIn("configuration_ordinal_unresolved", result.limits)
            workload = self.fixture(root, 310)
            selected = replace(
                workload,
                environment=workload.environment + (("QUARKUS_CONFIG_PROFILE_PARENT", "common"),),
            )
            result = mounted_quarkus_configuration(root, selected, profile="prod")
            self.assertIsNone(dict(result.properties)["quarkus.http.root-path"])
            self.assertIn("higher_configuration_source_unresolved", result.limits)

    def fixture(self, root, ordinal=310):
        (root / "quarkus.yaml").write_text(
            yaml.safe_dump_all(
                [
                    {
                        "apiVersion": "v1",
                        "kind": "Secret",
                        "metadata": {"name": "settings"},
                        "stringData": {
                            "application.properties": f"config_ordinal={ordinal}\nquarkus.http.root-path=/file\nprivate.key=private-quarkus-value\n"
                        },
                    },
                    {
                        "apiVersion": "v1",
                        "kind": "Pod",
                        "metadata": {"name": "api"},
                        "spec": {
                            "volumes": [{"name": "settings", "secret": {"secretName": "settings"}}],
                            "containers": [
                                {
                                    "name": "api",
                                    "image": "example/api",
                                    "env": [
                                        {"name": "QUARKUS_PROFILE", "value": "prod"},
                                        {
                                            "name": "QUARKUS_CONFIG_LOCATIONS",
                                            "value": "file:/etc/settings/application.properties",
                                        },
                                        {"name": "QUARKUS_HTTP_ROOT_PATH", "value": "/environment"},
                                    ],
                                    "volumeMounts": [
                                        {"name": "settings", "mountPath": "/etc/settings"}
                                    ],
                                }
                            ],
                        },
                    },
                ],
                sort_keys=False,
            )
        )
        return read_kubernetes(root).workloads[0]

    def test_file_ordinal_above_environment_wins(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            result = mounted_quarkus_configuration(root, self.fixture(root, 310), profile="prod")
            self.assertEqual(dict(result.properties)["quarkus.http.root-path"], "/file")
            self.assertNotIn("private-quarkus-value", repr(result))

    def test_lower_file_ordinal_loses_to_environment(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            result = mounted_quarkus_configuration(root, self.fixture(root, 290), profile="prod")
            self.assertEqual(dict(result.properties)["quarkus.http.root-path"], "/environment")

    def test_environment_file_ties_remain_explicit(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            result = mounted_quarkus_configuration(root, self.fixture(root, 300), profile="prod")
            self.assertIsNone(dict(result.properties)["quarkus.http.root-path"])
            self.assertIn("configuration_source_tie", result.limits)

    def test_unknown_higher_location_does_not_restore_a_lower_value(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            workload = self.fixture(root, 290)
            env = dict(workload.environment)
            env["QUARKUS_CONFIG_LOCATIONS"] += ",file:/missing.properties"
            result = mounted_quarkus_configuration(
                root, replace(workload, environment=tuple(env.items())), profile="prod"
            )
            self.assertIsNone(dict(result.properties)["quarkus.http.root-path"])
            self.assertIn("mounted_location_unresolved", result.limits)
