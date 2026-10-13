"""Shared resolution preserves the separate uncertainty and evolution policies."""

import unittest

from orchestrator.core.contracts.openapi_schema import resolve_schema
from orchestrator.logical_analysis.contract_analysis.openapi_compatibility import (
    OpenApiCompatibility,
)


class OpenApiResolutionTests(unittest.TestCase):
    def test_local_pointer_escaping_and_unresolved_references(self):
        schema = {"type": "integer"}
        document = {"components": {"a/b~c": schema}, "loop": {"$ref": "#/loop"}}
        self.assertIs(resolve_schema({"$ref": "#/components/a~1b~0c"}, document), schema)
        for reference in ("other.json#/value", "#/missing", "#/loop", None):
            with self.subTest(reference=reference):
                self.assertIsNone(resolve_schema({"$ref": reference}, document))

    def test_evolution_resolution_retains_errors_and_recursive_marker(self):
        checker = OpenApiCompatibility()
        document = {"loop": {"$ref": "#/loop"}}
        self.assertEqual(checker._resolve(document["loop"], document), {"$recursive": "#/loop"})
        self.assertIs(checker._resolve(False, document), False)
        with self.assertRaisesRegex(ValueError, "External"):
            checker._resolve({"$ref": "other.json#/value"}, document)
        with self.assertRaises(KeyError):
            checker._resolve({"$ref": "#/missing"}, document)
