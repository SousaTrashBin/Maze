"""Qualified scalar declaration comparisons abstain outside their evidence slice."""

import unittest
from dataclasses import replace

from orchestrator.core.java.models import JavaEndpoint
from orchestrator.logical_analysis.contracts.provider_response_drift import compare_scalar_response


def operation(kind):
    return {
        "responses": {
            "200": {
                "description": "OK",
                "content": {"application/json": {"schema": {"type": kind}}},
            }
        }
    }


class ProviderResponseDriftTests(unittest.TestCase):
    def setUp(self):
        self.endpoint = JavaEndpoint(
            "p",
            "p/Resource.java",
            3,
            ("/items",),
            False,
            False,
            methods=("GET",),
            response_type="java.lang.String",
            response_media=("application/json",),
        )

    def test_disjoint_scalar_response_is_reported(self):
        differences, gaps = compare_scalar_response(
            self.endpoint, operation("string"), operation("integer"), {}, {}
        )
        self.assertEqual(len(differences), 1)
        self.assertEqual(
            (differences[0].source_type, differences[0].declared_type), ("string", "integer")
        )
        self.assertFalse(gaps)

    def test_integer_response_can_fit_number_documentation(self):
        endpoint = replace(self.endpoint, response_type="int")
        self.assertEqual(
            compare_scalar_response(endpoint, operation("integer"), operation("number"), {}, {})[0],
            (),
        )
        endpoint = replace(self.endpoint, response_type="double")
        self.assertEqual(
            len(
                compare_scalar_response(
                    endpoint, operation("number"), operation("integer"), {}, {}
                )[0]
            ),
            1,
        )

    def test_unqualified_or_contradictory_inputs_abstain(self):
        cases = (
            (
                replace(self.endpoint, response_media=None),
                operation("string"),
                operation("integer"),
            ),
            (
                replace(self.endpoint, response_type="ResponseEntity<String>"),
                operation("string"),
                operation("integer"),
            ),
            (self.endpoint, operation("boolean"), operation("integer")),
            (self.endpoint, {"responses": {}}, operation("integer")),
            (self.endpoint, operation("string"), {"responses": {}}),
        )
        for endpoint, generated, declared in cases:
            with self.subTest(endpoint=endpoint):
                differences, gaps = compare_scalar_response(endpoint, generated, declared, {}, {})
                self.assertFalse(differences)
                self.assertTrue(gaps)

    def test_schema_constraints_and_composition_remain_unknown(self):
        for extra in ({"enum": ["x"]}, {"oneOf": [{"type": "string"}]}, {"nullable": True}):
            generated = operation("string")
            generated["responses"]["200"]["content"]["application/json"]["schema"].update(extra)
            differences, gaps = compare_scalar_response(
                self.endpoint, generated, operation("integer"), {}, {}
            )
            self.assertFalse(differences)
            self.assertTrue(gaps)

    def test_nested_reference_siblings_remain_unknown(self):
        declared = operation("integer")
        declared["responses"]["200"]["content"]["application/json"]["schema"] = {
            "$ref": "#/components/schemas/S"
        }
        document = {
            "components": {
                "schemas": {
                    "S": {"$ref": "#/components/schemas/N", "type": "string"},
                    "N": {"type": "integer"},
                }
            }
        }
        differences, gaps = compare_scalar_response(
            self.endpoint, operation("string"), declared, {}, document
        )
        self.assertFalse(differences)
        self.assertTrue(gaps)
