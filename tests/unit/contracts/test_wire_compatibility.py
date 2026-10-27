"""Directional wire projections must distinguish shapes from runtime guarantees."""

import unittest
from dataclasses import asdict, replace

from orchestrator.core.communication.http import RestOperation
from orchestrator.core.java.models import JavaDto, JavaField, JavaType
from orchestrator.core.java.serialization import SerializerKind
from orchestrator.logical_analysis.contracts.dto_compatibility import dto_response
from orchestrator.logical_analysis.contracts.request_compatibility import compare_request


class WireCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.call = RestOperation(
            "consumer",
            "producer",
            "Client.java",
            1,
            "POST",
            "/items",
            request_type="example.Item",
            response_type="example.Item",
            request_present=True,
            request_body_known=True,
            request_media=("application/json",),
        )

    def dto(self, fields, name="example.Item", serializer=SerializerKind.JACKSON):
        return JavaDto(
            "consumer",
            "Item.java",
            3,
            name,
            tuple(fields),
            (),
            serializer,
            ("Selected default Jackson model",),
        )

    def requests(self, dtos, schema, spec=None):
        return compare_request(
            self.call,
            tuple(dtos),
            {"requestBody": {"content": {"application/json": {"schema": schema}}}},
            spec or {},
        )

    def test_names_and_opposite_serialization_directions(self):
        item = self.dto(
            [
                JavaField("id", "java.lang.String", 4, "server_id", True, False, True),
                JavaField("secret", "java.lang.String", 5, "secret", False, True, True),
            ]
        )
        schema = {
            "type": "object",
            "properties": {"server_id": {"type": "boolean"}, "secret": {"type": "boolean"}},
        }
        issues, _ = self.requests([item], schema)
        self.assertEqual(len(issues), 1)
        self.assertIn("server_id", issues[0].message)
        response, _ = dto_response(self.call, (item,), (schema,), {})
        self.assertEqual(len(response), 1)
        self.assertIn("secret", response[0])

    def test_required_properties_are_projected_by_provider_direction(self):
        item = self.dto([])
        schema = {
            "type": "object",
            "required": ["server_id", "secret"],
            "properties": {
                "server_id": {"type": "string", "readOnly": True},
                "secret": {"type": "string", "writeOnly": True},
            },
        }
        issues, gaps = self.requests([item], schema)
        self.assertEqual(len(issues), 1)
        self.assertIn("secret", issues[0].message)
        self.assertFalse(any("server_id" in gap for gap in gaps))

    def test_nested_collections_report_wire_paths_and_scalar_direction(self):
        item = self.dto(
            [
                JavaField(
                    "children",
                    "java.util.List<example.Child>",
                    4,
                    shape=JavaType(
                        "array", "java.util.List<example.Child>", JavaType("named", "example.Child")
                    ),
                )
            ]
        )
        child = self.dto([JavaField("count", "double", 7)], "example.Child")
        schema = {
            "type": "object",
            "properties": {
                "children": {
                    "type": "array",
                    "items": {"type": "object", "properties": {"count": {"type": "integer"}}},
                }
            },
        }
        issues, _ = self.requests([item, child], schema)
        self.assertEqual(len(issues), 1)
        self.assertIn("children[].count", issues[0].message)
        self.assertEqual((issues[0].file, issues[0].line), ("Item.java", 7))
        response, gaps = dto_response(self.call, (item, child), (schema,), {})
        self.assertFalse(response)
        self.assertTrue(gaps)

    def test_uncertain_sibling_and_recursive_models_keep_independent_mismatch(self):
        item = self.dto(
            [
                JavaField("good", "double", 4),
                JavaField("opaque", "?Unknown", 5, shape=JavaType("unknown", "?Unknown")),
                JavaField("next", "example.Item", 6),
            ]
        )
        spec = {
            "components": {
                "schemas": {
                    "Item": {
                        "type": "object",
                        "properties": {
                            "good": {"type": "integer"},
                            "opaque": {"type": "object"},
                            "next": {"$ref": "#/components/schemas/Item"},
                        },
                    }
                }
            }
        }
        issues, gaps = self.requests([item], {"$ref": "#/components/schemas/Item"}, spec)
        self.assertEqual(len(issues), 1)
        self.assertTrue(any("recursive" in gap.lower() for gap in gaps))
        self.assertTrue(any("opaque" in gap for gap in gaps))

    def test_unknown_serializer_does_not_assert_annotated_shape(self):
        item = self.dto(
            [JavaField("value", "double", 4, "renamed", True, True, True)],
            serializer=SerializerKind.UNKNOWN,
        )
        schema = {"type": "object", "properties": {"renamed": {"type": "integer"}}}
        issues, gaps = self.requests([item], schema)
        self.assertFalse(issues)
        self.assertTrue(any("Jackson" in gap for gap in gaps))

    def test_custom_model_blocks_root_shape_and_requiredness_findings(self):
        item = self.dto([JavaField("value", "double", 4)], serializer=SerializerKind.UNSUPPORTED)
        schema = {
            "type": "object",
            "required": ["missing"],
            "properties": {"value": {"type": "integer"}, "missing": {"type": "string"}},
        }
        issues, gaps = self.requests([item], schema)
        response, response_gaps = dto_response(self.call, (item,), (schema,), {})
        self.assertFalse(issues)
        self.assertFalse(response)
        self.assertTrue(any("inapplicable" in gap for gap in (*gaps, *response_gaps)))

    def test_external_shape_kind_and_elements_must_match_the_declared_type(self):
        field = JavaField("count", "double", 4, "count", shape=JavaType("named", "double"))
        value = asdict(field)
        value["limits"] = []
        value["shape"] = {
            "kind": "array",
            "name": "double",
            "element": {"kind": "named", "name": "java.lang.String", "element": None},
        }
        with self.assertRaises(ValueError):
            JavaField.parse(value)

        value["type"] = "java.util.List<example.Child>"
        value["shape"]["name"] = value["type"]
        with self.assertRaises(ValueError):
            JavaField.parse(value)
        value["shape"] = {"kind": "named", "name": value["type"], "element": None}
        with self.assertRaises(ValueError):
            JavaField.parse(value)

    def test_arrays_and_sets_at_root_preserve_nested_leaf_paths(self):
        item = self.dto([JavaField("count", "double", 7)])
        schema = {
            "type": "array",
            "items": {"type": "object", "properties": {"count": {"type": "integer"}}},
        }
        for name in ("example.Item[]", "java.util.Set<example.Item>"):
            with self.subTest(name=name):
                self.call = replace(self.call, request_type=name, response_type=name)
                issues, _ = self.requests([item], schema)
                self.assertEqual(len(issues), 1)
                self.assertIn("[].count", issues[0].message)
                response, _ = dto_response(self.call, (item,), (schema,), {})
                self.assertFalse(response)

    def test_primitive_binary_and_character_arrays_keep_encoding_unknowns(self):
        for primitive in ("byte", "char"):
            for array_schema in (
                {"type": "string"},
                {"type": "array", "items": {"type": "integer"}},
            ):
                with self.subTest(primitive=primitive, schema=array_schema["type"]):
                    item = self.dto(
                        [
                            JavaField("special", primitive + "[]", 4),
                            JavaField("sibling", "java.lang.String", 5),
                        ]
                    )
                    schema = {
                        "type": "object",
                        "properties": {
                            "special": array_schema,
                            "sibling": {"type": "boolean"},
                        },
                    }
                    requests, request_gaps = self.requests([item], schema)
                    responses, response_gaps = dto_response(self.call, (item,), (schema,), {})
                    self.assertEqual(len(requests), 1)
                    self.assertEqual(len(responses), 1)
                    self.assertIn("sibling", requests[0].message)
                    self.assertIn("sibling", responses[0])
                    for gaps in (request_gaps, response_gaps):
                        self.assertTrue(any("special encoding" in gap.lower() for gap in gaps))


if __name__ == "__main__":
    unittest.main()
