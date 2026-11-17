"""Layout folder names exclude build output and tests, never same-named source packages."""

import unittest

from orchestrator.core.discovery.services import ignored


class LayoutFolderTests(unittest.TestCase):
    def test_only_folders_above_the_source_set_language_are_layout(self):
        kept = (
            "shop/src/main/java/com/acme/test/Probe.java",
            "shop/src/main/java/com/acme/deploy/Rollout.java",
            "shop/src/main/proto/com/acme/build/builds.proto",
            "src/main/resources/scripts/seed.yml",
        )
        skipped = (
            "shop/src/test/java/com/acme/ProbeTest.java",
            "shop/target/classes/Probe.java",
            "deploy/k8s/shop.yml",
            "tests/src/main/java/Fixture.java",
            "shop/.idea/workspace.xml",
        )
        for path in kept:
            with self.subTest(path=path):
                self.assertFalse(ignored(tuple(path.split("/"))))
        for path in skipped:
            with self.subTest(path=path):
                self.assertTrue(ignored(tuple(path.split("/"))))
        self.assertFalse(ignored(("shop", ".mvn", "wrapper.properties"), hidden=False))
