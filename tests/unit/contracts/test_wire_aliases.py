"""Jackson input aliases never become emitted request properties."""

import json
import unittest
from dataclasses import asdict

from orchestrator.core.communication.http import RestOperation
from orchestrator.core.contracts.openapi_schema import SchemaDirection
from orchestrator.core.java.models import JavaDto, JavaField, JavaType
from orchestrator.core.java.serialization import SerializerKind
from orchestrator.logical_analysis.contracts.wire_compatibility import compare_wire


class WireAliasTests(unittest.TestCase):
    def compare(self, fields, properties, direction=SchemaDirection.RESPONSE, required=()):
        call = RestOperation(
            "consumer",
            "producer",
            "Client.java",
            1,
            "POST",
            "/items",
            request_type="example.Payload",
            response_type="example.Payload",
        )
        dto = JavaDto(
            "consumer",
            "Payload.java",
            1,
            "example.Payload",
            tuple(fields),
            serializer=SerializerKind.JACKSON,
        )
        schema = {"type": "object", "properties": properties, "required": list(required)}
        return compare_wire(call, (dto,), schema, {}, direction)

    def field(self, name="value", kind="java.lang.String", aliases=("legacy",)):
        return JavaField(
            name,
            kind,
            3,
            name,
            jackson=True,
            shape=JavaType("named", kind),
            aliases=aliases,
        )

    def test_alias_is_accepted_in_response_but_never_emitted_for_required_request(self):
        field = self.field()
        issues, _ = self.compare([field], {"legacy": {"type": "string"}})
        self.assertFalse(issues)
        issues, _ = self.compare(
            [field],
            {"legacy": {"type": "integer"}},
            SchemaDirection.REQUEST,
            required=("legacy",),
        )
        self.assertEqual(len(issues), 1)
        self.assertIn("requires request field legacy", issues[0].message)

    def test_selected_alias_shape_is_compared_in_response_direction(self):
        issues, _ = self.compare([self.field()], {"legacy": {"type": "boolean"}})
        self.assertEqual(len(issues), 1)
        self.assertIn("legacy", issues[0].message)

    def test_primary_and_alias_alternatives_are_ambiguous_without_value_order(self):
        issues, gaps = self.compare(
            [self.field()], {"value": {"type": "boolean"}, "legacy": {"type": "string"}}
        )
        self.assertFalse(issues)
        self.assertTrue(any("alias" in gap.lower() and "ambig" in gap.lower() for gap in gaps))

    def test_alias_collision_keeps_unknown_and_preserves_independent_sibling_mismatch(self):
        fields = [
            self.field("first"),
            self.field("second", "boolean"),
            self.field("sibling", aliases=()),
        ]
        issues, gaps = self.compare(
            fields, {"legacy": {"type": "integer"}, "sibling": {"type": "boolean"}}
        )
        self.assertEqual(len(issues), 1)
        self.assertIn("sibling", issues[0].message)
        self.assertTrue(any("alias" in gap.lower() and "ambig" in gap.lower() for gap in gaps))

    def test_portable_alias_metadata_rejects_missing_or_forged_values(self):
        valid = json.loads(json.dumps(asdict(self.field())))
        self.assertEqual(JavaField.parse(valid).aliases, ("legacy",))
        for value in (None, "legacy", [""], ["legacy", "legacy"], [1]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                JavaField.parse(valid | {"aliases": value})
        with self.assertRaises(ValueError):
            JavaField.parse({k: v for k, v in valid.items() if k != "aliases"})
        with self.assertRaises(ValueError):
            JavaField.parse(valid | {"jackson": False})
