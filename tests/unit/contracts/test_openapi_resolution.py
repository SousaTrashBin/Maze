"""Local OpenAPI schema resolution preserves uncertainty."""

import unittest

from orchestrator.core.contracts.openapi_schema import resolve_schema


class OpenApiResolutionTests(unittest.TestCase):
    def test_local_pointer_escaping_and_unresolved_references(self):
        schema = {"type": "integer"}
        document = {"components": {"a/b~c": schema}, "loop": {"$ref": "#/loop"}}
        self.assertIs(resolve_schema({"$ref": "#/components/a~1b~0c"}, document), schema)
        self.assertIsNone(resolve_schema(False, document))
        for reference in ("other.json#/value", "#/missing", "#/loop", None):
            with self.subTest(reference=reference):
                self.assertIsNone(resolve_schema({"$ref": reference}, document))
