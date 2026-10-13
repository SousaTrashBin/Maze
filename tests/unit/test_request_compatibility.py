"""Request shape comparison must preserve direction and unresolved serialization."""

import unittest
from dataclasses import replace

from orchestrator.core.communication.http import RestOperation
from orchestrator.core.java.models import JavaDto, JavaField
from orchestrator.logical_analysis.contract_analysis.request_compatibility import (
    compare_request,
    request_compatibility,
)


class RequestCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.call = RestOperation(
            "consumer",
            "producer",
            "Client.java",
            1,
            "POST",
            "/items",
            request_type="java.lang.Integer",
            request_present=True,
            request_body_known=True,
            request_media=("application/json",),
        )

    def body(self, schema, extra=None):
        return {
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": schema}, **(extra or {})},
            }
        }

    def test_scalar_direction_and_composed_or_raw_shapes_are_conservative(self):
        integer = self.call
        number = replace(integer, request_type="java.lang.Double")
        clean, gaps = request_compatibility(integer, (), self.body({"type": "number"}), {})
        self.assertFalse(clean)
        self.assertTrue(gaps)
        issues, _ = request_compatibility(number, (), self.body({"type": "integer"}), {})
        self.assertEqual(len(issues), 1)
        self.assertEqual(
            issues[0],
            "producer request schema (integer) is incompatible with consumer body java.lang.Double.",
        )
        for call, schema in [
            (number, {"type": "integer", "oneOf": []}),
            (replace(integer, request_type="java.lang.String"), {"type": "integer"}),
        ]:
            issues, gaps = request_compatibility(call, (), self.body(schema), {})
            self.assertFalse(issues)
            self.assertTrue(gaps)

    def test_required_fields_and_unknown_dto_policy_are_separate(self):
        call = replace(self.call, request_type="Item")
        dto = JavaDto(
            "consumer", "Item.java", 1, "Item", (JavaField("name", "java.lang.String", 1),)
        )
        operation = self.body(
            {
                "type": "object",
                "required": ["id"],
                "properties": {"id": {"type": "integer"}, "name": {"type": "boolean"}},
            }
        )
        issues, gaps = request_compatibility(call, (dto,), operation, {})
        self.assertEqual(len(issues), 2)
        self.assertTrue(gaps)
        unknown = replace(dto, limits=("Custom serialization is unsupported.",))
        issues, gaps = request_compatibility(call, (unknown,), operation, {})
        self.assertFalse(issues)
        self.assertEqual(gaps, unknown.limits)

    def test_absent_body_and_media_selection_do_not_guess(self):
        operation = self.body({"type": "boolean"}, {"text/plain": {"schema": {"type": "string"}}})
        absent = replace(self.call, request_present=False, request_type=None)
        issues, gaps = request_compatibility(absent, (), operation, {})
        self.assertEqual(len(issues), 1)
        self.assertFalse(gaps)
        unknown = replace(self.call, request_media=None)
        issues, gaps = request_compatibility(unknown, (), operation, {})
        self.assertFalse(issues)
        self.assertTrue(gaps)
        alternatives = replace(self.call, request_media=("application/json", "text/plain"))
        issues, gaps = request_compatibility(alternatives, (), operation, {})
        self.assertFalse(issues)
        self.assertTrue(any("alternatives" in gap for gap in gaps))

    def test_structured_emphasis_retains_exact_observation_and_media_uncertainty(self):
        call = replace(self.call, request_type="Item")
        dto = JavaDto(
            "consumer", "Item.java", 4, "Item", (JavaField("name", "java.lang.String", 5),)
        )
        operation = self.body({"type": "object", "properties": {"name": {"type": "boolean"}}})
        observations, gaps = compare_request(call, (dto,), operation, {})
        original, original_gaps = request_compatibility(call, (dto,), operation, {})
        self.assertEqual(tuple(o.message for o in observations), original)
        self.assertEqual(gaps, original_gaps)
        self.assertEqual(
            [p.text for p in observations[0].fragments if p.emphasis],
            ["name", "boolean", "Item.name", "java.lang.String"],
        )
        self.assertEqual((observations[0].file, observations[0].line), ("Item.java", 5))
        alternatives = replace(call, request_media=("application/json", "text/plain"))
        observations, gaps = compare_request(alternatives, (dto,), operation, {})
        self.assertFalse(observations)
        self.assertTrue(any("alternatives" in gap for gap in gaps))
