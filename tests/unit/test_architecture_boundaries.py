"""Prevent the dependency backedges removed by the responsibility refactor."""

import ast
import unittest
from pathlib import Path


class ArchitectureBoundaryTests(unittest.TestCase):
    def test_core_codecs_comparators_and_evaluation_keep_their_boundaries(self):
        root = Path(__file__).resolve().parents[2] / "orchestrator"
        for path in root.rglob("*.py"):
            relative = path.relative_to(root)
            for node in ast.walk(ast.parse(path.read_text())):
                if not isinstance(node, ast.ImportFrom) or node.module is None:
                    continue
                with self.subTest(module=relative, imported=node.module):
                    if relative.parts[0] == "core":
                        self.assertFalse(node.module.startswith("orchestrator.pipeline"))
                    if relative.parts[0] == "evaluation" and path.name != "__main__.py":
                        self.assertNotEqual(node.module, "orchestrator.evaluation.cli")
                    if path.name == "artifact_codecs.py":
                        self.assertNotEqual(
                            node.module, "orchestrator.pipeline.preparation.coordinator"
                        )
                    if path.stem in {
                        "dto_compatibility",
                        "wire_compatibility",
                        "request_compatibility",
                    }:
                        self.assertNotEqual(
                            node.module,
                            "orchestrator.logical_analysis.contracts.rest_compatibility",
                        )
