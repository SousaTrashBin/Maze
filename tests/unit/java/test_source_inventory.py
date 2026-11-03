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

    def test_captured_diamond_reuses_hashes_and_library_scans_without_rediscovery(self):
        from collections import Counter

        from orchestrator.core.capture import capture
        from orchestrator.core.discovery.inventory import BuildModule, ModuleRole, ProjectInventory

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            services = (Service("first", "first"), Service("second", "second"))
            modules = tuple(
                BuildModule(name, "maven", role, project_dependencies=dependencies)
                for name, role, dependencies in (
                    ("first", ModuleRole.APPLICATION, ("left", "right")),
                    ("second", ModuleRole.APPLICATION, ("left", "right")),
                    ("left", ModuleRole.LIBRARY, ("base",)),
                    ("right", ModuleRole.LIBRARY, ("base",)),
                    ("base", ModuleRole.LIBRARY, ()),
                )
            )
            for module in modules:
                source = root / module.root / "src/main/java/Example.java"
                source.parent.mkdir(parents=True)
                source.write_text("class Example {}")
            captured = capture(root)
            inventory = ProjectInventory(modules)
            walk = Path.walk
            scans = []

            def scan(path, *args, **kwargs):
                scans.append(path)
                return walk(path, *args, **kwargs)

            with (
                patch(
                    "orchestrator.core.discovery.inventory.project_inventory",
                    side_effect=AssertionError("No rediscovery"),
                ),
                patch(
                    "orchestrator.core.java.inputs.java_runtime_version",
                    return_value="test-runtime",
                ),
                patch.object(
                    Path, "read_bytes", side_effect=AssertionError("Reuse captured hashes")
                ),
                patch.object(Path, "walk", scan),
            ):
                inputs = source_inputs(
                    root, services, inventory=inventory, file_hashes=captured.file_hashes
                )
            self.assertEqual(Counter(scans), Counter(root / m.root for m in modules))
            resolution = tuple(
                f"{name}/src/main/java/Example.java" for name in ("base", "left", "right")
            )
            for service, item in zip(services, inputs, strict=True):
                self.assertEqual(
                    [s.path for s in item.sources], [f"{service.root}/src/main/java/Example.java"]
                )
                self.assertEqual(tuple(s.path for s in item.resolution_sources), resolution)
                self.assertTrue(
                    all(
                        s.sha256 == captured.file_hashes[s.path]
                        for s in (*item.sources, *item.resolution_sources)
                    )
                )
            verify_inputs(root, inputs, services)
            (root / resolution[0]).write_text("class Changed {}")
            with self.assertRaisesRegex(ValueError, "changed"):
                verify_inputs(root, inputs, services)
            with (
                patch(
                    "orchestrator.core.java.inputs.java_runtime_version",
                    return_value="test-runtime",
                ),
                self.assertRaisesRegex(ValueError, "captured"),
            ):
                source_inputs(root, services, inventory=inventory, file_hashes={})
