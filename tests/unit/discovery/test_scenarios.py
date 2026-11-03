"""Deployment inventory is deterministic and never merges independent inputs."""

import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from orchestrator.core.discovery.deployment_selection import deployment_selections


class ScenarioDiscoveryTests(unittest.TestCase):
    def test_compose_identity_survives_changes_but_fingerprint_does_not(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "compose.yaml"
            path.write_text("services: {api: {image: example:v1}}\n")
            before = deployment_selections(root)
            path.write_text("services: {api: {image: example:v2}}\n")
            after = deployment_selections(root)
            self.assertEqual(before[0].id, after[0].id)
            self.assertNotEqual(before[0].fingerprint, after[0].fingerprint)

    def test_kubernetes_files_share_directory_but_other_environments_do_not(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            for environment in ("dev", "prod"):
                directory = root / environment
                directory.mkdir()
                for name, kind in (("workload", "Deployment"), ("service", "Service")):
                    (directory / f"{name}.yaml").write_text(
                        f"apiVersion: v1\nkind: {kind}\nmetadata: {{name: api}}\n"
                    )
            scenarios = deployment_selections(root)
            self.assertEqual(len(scenarios), 2)
            self.assertTrue(all(len(s.inputs) == 2 for s in scenarios))
            self.assertTrue(all(s.limits for s in scenarios))

    def test_secrets_are_not_retained_and_templates_are_not_parsed(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "secret.yaml").write_text(
                "apiVersion: v1\nkind: Secret\nmetadata: {name: credentials}\nstringData: {password: hidden-value}\n"
            )
            (root / "unrelated.yaml").write_text("name: ordinary application configuration\n")
            templates = root / "charts" / "templates"
            templates.mkdir(parents=True)
            (templates / "broken.yaml").write_text("{{ invalid template")
            scenarios = deployment_selections(root)
            self.assertEqual(len(scenarios), 1)
            self.assertNotIn("hidden-value", repr(scenarios))
            self.assertEqual(scenarios[0].inputs[0].path, "secret.yaml")

    def test_symbolic_links_cannot_supply_deployment_inputs(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "real.yaml").write_text("services: {}")
            (root / "compose.yaml").symlink_to(root / "real.yaml")
            with self.assertRaisesRegex(ValueError, "symbolic"):
                deployment_selections(root)

    def test_automatic_eligibility_is_independent_of_diagnostic_text(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            compose = root / "compose.yaml"
            compose.write_text("services: {api: {image: example}}")
            candidate = deployment_selections(root)[0]
            self.assertTrue(candidate.automatic_context_eligible)
            changed = replace(candidate, limits=("Reworded advisory with no policy prefix.",))
            self.assertTrue(changed.automatic_context_eligible)
            self.assertEqual(changed.fingerprint, candidate.fingerprint)
            compose.unlink()
            for name in ("first", "second"):
                (root / f"{name}.yaml").write_text(
                    "apiVersion: v1\nkind: Pod\nmetadata: {name: api}\n"
                    "spec: {containers: [{name: api, image: example}]}\n"
                )
            alternatives = deployment_selections(root)
            self.assertEqual(len(alternatives), 2)
            for alternative in alternatives:
                self.assertFalse(alternative.automatic_context_eligible)
                self.assertFalse(replace(alternative, limits=()).automatic_context_eligible)
                self.assertTrue(alternative.limits)
