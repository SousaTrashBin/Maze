"""Explicit profile variants filter deployments without changing repository source files."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.discovery.compose import read_compose
from orchestrator.core.discovery.deployment import DeploymentContext
from orchestrator.core.discovery.deployment_selection import deployment_selections


class ComposeProfileTests(unittest.TestCase):
    def test_declared_profile_has_a_stable_explicit_scenario(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "compose.yaml").write_text(
                "services: {api: {image: api}, worker: {image: worker, profiles: [jobs]}}"
            )
            scenarios = deployment_selections(root)
            self.assertEqual({s.profiles for s in scenarios}, {(), ("jobs",)})
            for profile, expected in (((), {"api"}), (("jobs",), {"api", "worker"})):
                context = DeploymentContext(
                    root, "selected", "", (), (), (), ("compose.yaml",), profile
                )
                _ingestion_cache = ExtractionCache(root, deployment_context=context)
                actual = read_compose(root, cache=_ingestion_cache).services
                self.assertEqual({s.name for s in actual}, expected)
                self.assertTrue(all("profiles" not in s.configuration_limits for s in actual))
