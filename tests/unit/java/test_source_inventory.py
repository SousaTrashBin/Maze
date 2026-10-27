"""Ownership and identity checks survive a pruned, single-pass inventory."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.discovery.services import Service
from orchestrator.core.java.inputs import source_inputs, verify_inputs


class SourceInventoryTests(unittest.TestCase):
    def test_nested_ownership_ignored_trees_and_mutations(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch(
                "orchestrator.core.java.inputs.java_runtime_version", return_value="test-runtime"
            ),
        ):
            root = Path(directory).resolve()
            paths = (
                "src/main/java/Root.java",
                "child/src/main/java/Child.java",
                "child/grand/src/main/java/Grand.java",
                "target/src/main/java/Ignore.java",
                "child/.hidden/Ignore.java",
            )
            for relative in paths:
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("class Example {}")
            services = tuple(
                Service(name, path)
                for name, path in (("root", "."), ("child", "child"), ("grand", "child/grand"))
            )
            inputs = source_inputs(root, services)
            self.assertEqual(
                tuple(tuple(i.path for i in value.sources) for value in inputs),
                ((paths[0],), (paths[1],), (paths[2],)),
            )
            self.assertEqual(
                tuple(value.source_roots for value in inputs),
                (("src/main/java",), ("child/src/main/java",), ("child/grand/src/main/java",)),
            )
            verify_inputs(root, inputs, services)
            (root / paths[1]).write_text("class Changed {}")
            with self.assertRaisesRegex(ValueError, "changed"):
                verify_inputs(root, inputs, services)
            (root / paths[1]).unlink()
            (root / paths[1]).symlink_to(root / paths[0])
            with self.assertRaisesRegex(ValueError, "symbolic"):
                source_inputs(root, services)
