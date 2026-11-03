"""Mounted Spring configuration follows explicit locations and keeps values private."""

import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from orchestrator.core.discovery.kubernetes import read_kubernetes
from orchestrator.core.discovery.mounted_spring import mounted_spring_configuration


class MountedSpringTests(unittest.TestCase):
    def test_later_yaml_document_overrides_earlier_active_document(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(
                root,
                "spring.config.activate.on-profile: docker\nserver.servlet.context-path: /earlier\n---\nserver.servlet.context-path: /later\n",
            )
            path = root / "config.yaml"
            path.write_text(path.read_text().replace("application.properties", "application.yaml"))
            result = mounted_spring_configuration(
                root, read_kubernetes(root).workloads[0], profile="docker"
            )
            self.assertEqual(dict(result.properties)["server.servlet.context-path"], "/later")

    def test_local_mounted_imports_override_declaration_and_keep_profile_variants(self):
        import yaml

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(
                root, "spring.config.import=extra.properties\nserver.servlet.context-path=/base\n"
            )
            path = root / "config.yaml"
            records = list(yaml.safe_load_all(path.read_text()))
            records[0]["data"].update(
                {
                    "extra.properties": "server.servlet.context-path=/imported\n",
                    "extra-docker.properties": "server.servlet.context-path=/profile\n",
                }
            )
            path.write_text(yaml.safe_dump_all(records))
            result = mounted_spring_configuration(
                root, read_kubernetes(root).workloads[0], profile="docker"
            )
            self.assertEqual(dict(result.properties)["server.servlet.context-path"], "/profile")
            self.assertIn("/etc/settings/extra-docker.properties", result.sources)

    def test_cyclic_mounted_imports_are_unknown(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            workload = self.fixture(
                root,
                "spring.config.import=application.properties\nserver.servlet.context-path=/unsafe\n",
            )
            result = mounted_spring_configuration(root, workload, profile="docker")
            self.assertIsNone(dict(result.properties)["server.servlet.context-path"])
            self.assertIn("mounted_import_cycle_or_limit", result.limits)

    def test_shared_placeholder_expansion_has_a_size_bound(self):
        from orchestrator.core.discovery.resolution import expand

        result = expand({"BIG": "x" * 1048577}, "${BIG}")
        self.assertTrue("${" in result)
        self.assertLessEqual(len(result), 1048576)

    def test_unknown_additional_location_wins_over_known_replacement(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            workload = self.fixture(root)
            selected = replace(
                workload,
                environment=workload.environment + (("SPRING_CONFIG_ADDITIONAL_LOCATION", None),),
            )
            result = mounted_spring_configuration(root, selected, profile="docker")
            self.assertIsNone(dict(result.properties)["server.servlet.context-path"])

    def test_profile_variant_overrides_the_base_file(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            import yaml

            path = root / "config.yaml"
            records = list(yaml.safe_load_all(path.read_text()))
            records[0]["data"]["application-docker.properties"] = (
                "server.servlet.context-path=/profile\n"
            )
            path.write_text(yaml.safe_dump_all(records))
            result = mounted_spring_configuration(
                root, read_kubernetes(root).workloads[0], profile="docker"
            )
            self.assertEqual(dict(result.properties)["server.servlet.context-path"], "/profile")

    def test_yaml_profile_documents_override_default_documents(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(
                root,
                "server.servlet.context-path: /default\n---\nspring.config.activate.on-profile: docker\nserver.servlet.context-path: /profile\n",
            )
            path = root / "config.yaml"
            path.write_text(path.read_text().replace("application.properties", "application.yaml"))
            result = mounted_spring_configuration(
                root, read_kubernetes(root).workloads[0], profile="docker"
            )
            self.assertEqual(dict(result.properties)["server.servlet.context-path"], "/profile")

    def test_unknown_import_and_higher_json_source_cannot_claim_known_properties(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            workload = self.fixture(
                root,
                "spring.config.import=optional:configserver:http://unavailable\nserver.servlet.context-path=/unsafe\n",
            )
            result = mounted_spring_configuration(root, workload, profile="docker")
            self.assertIsNone(dict(result.properties)["server.servlet.context-path"])
            known = replace(
                workload,
                environment=workload.environment
                + (("SERVER_SERVLET_CONTEXT_PATH", "/environment"),),
            )
            self.assertEqual(
                dict(mounted_spring_configuration(root, known, profile="docker").properties)[
                    "server.servlet.context-path"
                ],
                "/environment",
            )
            higher = replace(
                known,
                environment=known.environment
                + (("SPRING_APPLICATION_JSON", '{"server":{"servlet":{"context-path":"/json"}}}'),),
            )
            self.assertIsNone(
                dict(mounted_spring_configuration(root, higher, profile="docker").properties)[
                    "server.servlet.context-path"
                ]
            )

    def fixture(
        self,
        root,
        text="server.servlet.context-path=/mounted\nsecret.value=private-mounted-value\n",
    ):
        import yaml

        (root / "config.yaml").write_text(
            yaml.safe_dump_all(
                [
                    {
                        "apiVersion": "v1",
                        "kind": "ConfigMap",
                        "metadata": {"name": "settings"},
                        "data": {"application.properties": text},
                    },
                    {
                        "apiVersion": "v1",
                        "kind": "Pod",
                        "metadata": {"name": "api"},
                        "spec": {
                            "volumes": [{"name": "settings", "configMap": {"name": "settings"}}],
                            "containers": [
                                {
                                    "name": "api",
                                    "image": "example/api",
                                    "env": [
                                        {"name": "SPRING_PROFILES_ACTIVE", "value": "docker"},
                                        {
                                            "name": "SPRING_CONFIG_LOCATION",
                                            "value": "file:/etc/settings/application.properties",
                                        },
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

    def test_explicit_mounted_file_loads_properties_without_public_values(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            workload = self.fixture(root)
            result = mounted_spring_configuration(root, workload, profile="docker")
            self.assertEqual(dict(result.properties)["server.servlet.context-path"], "/mounted")
            self.assertNotIn("private-mounted-value", repr(result))
            self.assertEqual(result.sources, ("/etc/settings/application.properties",))

    def test_environment_override_and_unknown_override_keep_precedence(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            workload = self.fixture(root)
            for override, expected in (("/environment", "/environment"), (None, None)):
                selected = replace(
                    workload,
                    environment=workload.environment + (("SERVER_SERVLET_CONTEXT_PATH", override),),
                )
                result = mounted_spring_configuration(root, selected, profile="docker")
                self.assertEqual(dict(result.properties)["server.servlet.context-path"], expected)

    def test_unknown_higher_location_obscures_lower_properties(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            workload = self.fixture(root)
            env = dict(workload.environment)
            env["SPRING_CONFIG_LOCATION"] += ",file:/unavailable.properties"
            result = mounted_spring_configuration(
                root, replace(workload, environment=tuple(env.items())), profile="docker"
            )
            self.assertIsNone(dict(result.properties)["server.servlet.context-path"])
            self.assertIn("mounted_location_unresolved", result.limits)

    def test_unavailable_envfrom_cannot_make_mounted_values_known(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            import yaml

            path = root / "config.yaml"
            records = list(yaml.safe_load_all(path.read_text()))
            records[1]["spec"]["containers"][0]["envFrom"] = [{"configMapRef": {"name": "absent"}}]
            path.write_text(yaml.safe_dump_all(records))
            workload = read_kubernetes(root).workloads[0]
            result = mounted_spring_configuration(root, workload, profile="docker")
            self.assertIsNone(dict(result.properties)["server.servlet.context-path"])
