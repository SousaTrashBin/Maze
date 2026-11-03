"""Default mounted configuration discovery uses declared container working directories."""

import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from orchestrator.core.discovery.dockerfile import read_dockerfile
from orchestrator.core.discovery.kubernetes import read_kubernetes
from orchestrator.core.discovery.mounted_quarkus import mounted_quarkus_configuration
from orchestrator.core.discovery.mounted_spring import mounted_spring_configuration


class DefaultLocationTests(unittest.TestCase):
    def test_quarkus_default_dotenv_is_not_silently_ignored(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root, "quarkus")
            path = root / "pod.yaml"
            records = list(yaml.safe_load_all(path.read_text()))
            records[0]["data"]["dotenv"] = "QUARKUS_HTTP_ROOT_PATH=/unmodeled\n"
            records[1]["spec"]["volumes"][0]["configMap"]["items"].append(
                {"key": "dotenv", "path": ".env"}
            )
            path.write_text(yaml.safe_dump_all(records))
            result = mounted_quarkus_configuration(
                root, read_kubernetes(root).workloads[0], profile="prod"
            )
            self.assertIsNone(dict(result.properties)["quarkus.http.root-path"])
            self.assertIn("default_dotenv_unsupported", result.limits)

    def test_spring_profile_group_is_applied_after_default_documents(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            path = root / "pod.yaml"
            records = list(yaml.safe_load_all(path.read_text()))
            records[0]["data"]["profile.properties"] = "server.servlet.context-path=/profile\n"
            records[0]["data"]["later.properties"] = "server.servlet.context-path=/config-default\n"
            records[1]["spec"]["volumes"][0]["configMap"]["items"] = [
                {"key": "application.properties", "path": "application.properties"},
                {"key": "profile.properties", "path": "application-prod.properties"},
                {"key": "later.properties", "path": "config/application.properties"},
            ]
            path.write_text(yaml.safe_dump_all(records))
            result = mounted_spring_configuration(
                root, read_kubernetes(root).workloads[0], profile="prod"
            )
            self.assertEqual(dict(result.properties)["server.servlet.context-path"], "/profile")

    def test_incomplete_directory_cannot_prove_default_files_absent(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.fixture(root)
            path = root / "pod.yaml"
            records = list(yaml.safe_load_all(path.read_text()))
            records[1]["spec"]["containers"][0]["volumeMounts"][0]["mountPath"] = "/app/config"
            path.write_text(yaml.safe_dump_all(records))
            result = mounted_spring_configuration(
                root, read_kubernetes(root).workloads[0], profile="prod"
            )
            self.assertIsNone(dict(result.properties)["server.servlet.context-path"])
            self.assertIn("default_namespace_unresolved", result.limits)

    def fixture(self, root, framework="spring"):
        records = [
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {"name": "config"},
                "data": {
                    "application.properties": (
                        "server.servlet.context-path=/default\n"
                        if framework == "spring"
                        else "quarkus.http.root-path=/default\n"
                    )
                },
            },
            {
                "apiVersion": "v1",
                "kind": "Pod",
                "metadata": {"name": "api"},
                "spec": {
                    "volumes": [{"name": "config", "configMap": {"name": "config"}}],
                    "containers": [
                        {
                            "name": "api",
                            "image": "example/api",
                            "workingDir": "/app",
                            "env": [
                                {
                                    "name": "SPRING_PROFILES_ACTIVE"
                                    if framework == "spring"
                                    else "QUARKUS_PROFILE",
                                    "value": "prod",
                                }
                            ],
                            "volumeMounts": [{"name": "config", "mountPath": "/app"}],
                        }
                    ],
                },
            },
        ]
        if framework == "quarkus":
            records[0]["data"] = {"application.properties": "quarkus.http.root-path=/default\n"}
            records[1]["spec"]["volumes"][0]["configMap"]["items"] = [
                {"key": "application.properties", "path": "config/application.properties"}
            ]
        (root / "pod.yaml").write_text(yaml.safe_dump_all(records, sort_keys=False))
        return read_kubernetes(root).workloads[0]

    def test_docker_workdir_is_stage_scoped_and_relative_paths_need_a_base(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "Dockerfile"
            path.write_text("FROM java AS base\nWORKDIR /app\nWORKDIR service\nFROM base\n")
            self.assertEqual(read_dockerfile(root, path).working_directory, "/app/service")
            path.write_text("FROM java AS build\nWORKDIR /builder\nFROM java\nWORKDIR relative\n")
            self.assertIsNone(read_dockerfile(root, path).working_directory)

    def test_spring_default_mount_is_loaded_under_known_workdir(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            workload = self.fixture(root)
            self.assertEqual(workload.working_directory, "/app")
            result = mounted_spring_configuration(root, workload, profile="prod")
            self.assertEqual(dict(result.properties)["server.servlet.context-path"], "/default")
            self.assertNotIn("mounted_locations_unselected", result.limits)

    def test_unknown_workdir_does_not_guess_a_default_root(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            workload = replace(self.fixture(root), working_directory=None)
            result = mounted_spring_configuration(root, workload, profile="prod")
            self.assertIn("working_directory_unresolved", result.limits)

    def test_quarkus_default_config_directory_uses_ordinal_260(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            workload = self.fixture(root, "quarkus")
            result = mounted_quarkus_configuration(root, workload, profile="prod")
            self.assertEqual(dict(result.properties)["quarkus.http.root-path"], "/default")
            self.assertNotIn("mounted_locations_unselected", result.limits)
