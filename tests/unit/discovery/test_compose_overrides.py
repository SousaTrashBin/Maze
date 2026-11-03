"""Conventional Compose assemblies merge supported inputs without duplicating services."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from orchestrator.core.discovery.compose import read_compose
from orchestrator.core.discovery.deployment_selection import deployment_selections


class ComposeOverrideTests(unittest.TestCase):
    def test_override_changes_fingerprint_without_changing_base_identity(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "compose.yaml").write_text("services: {api: {image: api}}")
            initial = deployment_selections(root)[0]
            override = root / "compose.override.yaml"
            override.write_text("services: {api: {environment: {PROFILE: dev}}}")
            assembled = deployment_selections(root)[0]
            self.assertEqual(initial.id, assembled.id)
            self.assertNotEqual(initial.fingerprint, assembled.fingerprint)
            override.write_text("services: {api: {environment: {PROFILE: prod}}}")
            self.assertNotEqual(assembled.fingerprint, deployment_selections(root)[0].fingerprint)

    def test_environment_override_and_build_mapping_preserve_base_context(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "app").mkdir()
            (root / "compose.yaml").write_text(
                "services:\n  api:\n    build: ./app\n    environment: {PROFILE: base, RETAINED: yes-value}\n"
            )
            (root / "compose.override.yaml").write_text(
                "services:\n  api:\n    build: {dockerfile: CustomDockerfile}\n    environment: [PROFILE=override]\n"
            )
            services = read_compose(root).services
            self.assertEqual(len(services), 1)
            self.assertEqual(services[0].root, "app")
            self.assertEqual(
                dict(services[0].environment), {"PROFILE": "override", "RETAINED": "yes-value"}
            )
            self.assertIn("compose.override.yaml", services[0].inputs)
            source = next(
                s
                for k, v, s in services[0].environment_sources
                if k == "PROFILE" and v == "override"
            )
            self.assertEqual(source.file, "compose.override.yaml")
            scenarios = deployment_selections(root)
            self.assertEqual(len(scenarios), 1)
            self.assertEqual(
                [i.path for i in scenarios[0].inputs], ["compose.yaml", "compose.override.yaml"]
            )

    def test_ordered_env_files_and_unknown_overrides_do_not_revive_base(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "base.env").write_text("VALUE=base\nKEEP=retained\n")
            (root / "last.env").write_text("VALUE=override\n")
            (root / "compose.yaml").write_text(
                "services: {api: {image: api, env_file: base.env, environment: {UNKNOWN: base}}}"
            )
            (root / "compose.override.yaml").write_text(
                'services: {api: {env_file: last.env, environment: {UNKNOWN: "${UNSET}"}}}'
            )
            service = read_compose(root).services[0]
            self.assertEqual(dict(service.environment), {"KEEP": "retained", "VALUE": "override"})
            self.assertIn("UNKNOWN", service.unresolved_environment)

    def test_unsupported_volume_override_and_ambiguous_companions_fail_closed(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "compose.yaml").write_text(
                'services: {api: {image: api, volumes: ["./data:/data"]}}'
            )
            override = root / "compose.override.yaml"
            override.write_text('services: {api: {volumes: ["./other:/data"]}}')
            with self.assertRaisesRegex(ValueError, "volume"):
                read_compose(root)
            override.write_text("services: {api: {environment: {A: b}}}")
            (root / "compose.override.yml").write_text("services: {}")
            with self.assertRaisesRegex(ValueError, "override"):
                deployment_selections(root)
