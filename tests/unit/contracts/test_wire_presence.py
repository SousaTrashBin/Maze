"""Directional presence/null rules from the independently witnessed Jackson subset."""

import json
import unittest
from dataclasses import asdict, replace

from orchestrator.core.communication.http import RestOperation
from orchestrator.core.contracts.openapi_schema import SchemaDirection
from orchestrator.core.java.models import JavaDto, JavaField, JavaType
from orchestrator.core.java.serialization import SerializerKind
from orchestrator.core.results import Severity
from orchestrator.logical_analysis.contracts.request_compatibility import compare_request
from orchestrator.logical_analysis.contracts.wire_compatibility import compare_wire


class WirePresenceTests(unittest.TestCase):
    def setUp(self):
        self.call = RestOperation(
            "consumer",
            "producer",
            "Client.java",
            1,
            "POST",
            "/items",
            request_type="example.Payload",
            response_type="example.Payload",
            request_body_known=True,
            request_present=True,
            request_media=("application/json",),
        )

    def field(self, name="value", java_type="java.lang.String", **policy):
        return JavaField(
            name,
            java_type,
            3,
            name,
            jackson=True,
            shape=JavaType("named", java_type),
            **{"omit_null": False, "rejects_null": False, "required_on_input": False, **policy},
        )

    def dto(self, fields, *, name="example.Payload", ignores_unknown=None):
        return JavaDto(
            "consumer",
            "Payload.java",
            1,
            name,
            tuple(fields),
            serializer=SerializerKind.JACKSON,
            serializer_evidence=("Selected default Jackson model",),
            ignores_unknown=ignores_unknown,
        )

    def compare(self, fields, schema, *, request=False, version="3.0.3", other_dtos=()):
        return compare_wire(
            self.call,
            (self.dto(fields), *other_dtos),
            schema,
            {"openapi": version},
            SchemaDirection.REQUEST if request else SchemaDirection.RESPONSE,
        )

    def object(self, value, *, required=False, **keywords):
        return {
            "type": "object",
            "properties": {"value": value},
            "required": ["value"] if required else [],
            **keywords,
        }

    def test_reference_request_null_is_potential_and_optional_does_not_mean_nullable(self):
        for required in (False, True):
            with self.subTest(required=required):
                issues, _ = self.compare(
                    [self.field()], self.object({"type": "string"}, required=required), request=True
                )
                self.assertEqual(len(issues), 1)
                self.assertIs(issues[0].severity, Severity.WARNING)
                self.assertIn("null", issues[0].message.lower())
                self.assertIn("value", issues[0].message)
        issues, _ = self.compare(
            [self.field()], self.object({"type": "string", "nullable": True}), request=True
        )
        self.assertFalse(issues)

    def test_non_null_inclusion_moves_risk_from_null_to_required_presence(self):
        field = self.field(omit_null=True)
        issues, _ = self.compare([field], self.object({"type": "string"}), request=True)
        self.assertFalse(issues)
        issues, _ = self.compare(
            [field], self.object({"type": "string", "nullable": True}, required=True), request=True
        )
        self.assertEqual(len(issues), 1)
        self.assertIs(issues[0].severity, Severity.WARNING)
        self.assertIn("value", issues[0].message)
        self.assertTrue(
            any(word in issues[0].message.lower() for word in ("absent", "missing", "omit"))
        )

    def test_primitive_request_has_no_null_or_non_null_omission_risk(self):
        issues, _ = self.compare(
            [self.field(java_type="int", omit_null=True)],
            self.object({"type": "integer"}, required=True),
            request=True,
        )
        self.assertFalse(issues)

    def test_extra_request_property_distinguishes_guaranteed_and_conditional_emission(self):
        closed = {"type": "object", "properties": {}, "additionalProperties": False}
        for omit_null, expected in ((False, Severity.ERROR), (True, Severity.WARNING)):
            with self.subTest(omit_null=omit_null):
                issues, _ = self.compare([self.field(omit_null=omit_null)], closed, request=True)
                self.assertEqual(len(issues), 1)
                self.assertIs(issues[0].severity, expected)
                self.assertIn("value", issues[0].message)
        issues, _ = self.compare(
            [self.field()], {**closed, "additionalProperties": True}, request=True
        )
        self.assertFalse(issues)

    def test_unknown_null_policy_and_serializer_retain_gaps_without_definite_findings(self):
        issues, gaps = self.compare(
            [self.field(omit_null=None)], self.object({"type": "string"}), request=True
        )
        self.assertFalse(issues)
        self.assertTrue(any("null" in gap.lower() for gap in gaps))
        dto = replace(self.dto([self.field()]), serializer=SerializerKind.UNKNOWN)
        issues, gaps = compare_wire(
            self.call,
            (dto,),
            self.object({"type": "string"}),
            {"openapi": "3.0.3"},
            SchemaDirection.REQUEST,
        )
        self.assertFalse(issues)
        self.assertTrue(gaps)

    def test_nullable_response_against_null_rejecting_setter_is_potential(self):
        issues, _ = self.compare(
            [self.field(rejects_null=True)],
            self.object({"type": "string", "nullable": True}, required=True),
        )
        self.assertEqual(len(issues), 1)
        self.assertIs(issues[0].severity, Severity.WARNING)
        self.assertIn("null", issues[0].message.lower())
        issues, _ = self.compare(
            [self.field(rejects_null=True)], self.object({"type": "string"}, required=True)
        )
        self.assertFalse(issues)

    def test_null_rejecting_setter_does_not_imply_required_presence(self):
        for java_type in ("int", "java.lang.Integer", "java.lang.String"):
            with self.subTest(java_type=java_type):
                issues, _ = self.compare(
                    [self.field(java_type=java_type, rejects_null=True)],
                    {"type": "object", "properties": {}, "additionalProperties": False},
                )
                self.assertFalse(issues)

    def test_explicit_null_and_missing_values_remain_distinct_for_default_consumers(self):
        schema = self.object({"type": "null"}, required=True)
        for java_type, required in (
            ("int", False),
            ("java.lang.Integer", False),
            ("java.lang.String", False),
            ("java.lang.String", True),
        ):
            with self.subTest(java_type=java_type, required=required):
                issues, _ = self.compare(
                    [self.field(java_type=java_type, required_on_input=required)],
                    schema,
                    version="3.1.0",
                )
                self.assertFalse(issues)

    def test_required_record_optional_response_is_potential_but_closed_absence_is_exact(self):
        required = self.field(required_on_input=True)
        issues, _ = self.compare([required], self.object({"type": "string"}))
        self.assertEqual(len(issues), 1)
        self.assertIs(issues[0].severity, Severity.WARNING)
        issues, _ = self.compare(
            [required], {"type": "object", "properties": {}, "additionalProperties": False}
        )
        self.assertEqual(len(issues), 1)
        self.assertIs(issues[0].severity, Severity.ERROR)
        self.assertIn("value", issues[0].message)

    def test_required_input_presence_uses_supported_deserialization_aliases(self):
        field = self.field(required_on_input=True, aliases=("legacy",))
        schema = {
            "type": "object",
            "properties": {"legacy": {"type": "string"}},
            "required": ["legacy"],
            "additionalProperties": False,
        }
        issues, _ = self.compare([field], schema)
        self.assertFalse(issues)
        issues, _ = self.compare([field], {**schema, "required": []})
        self.assertEqual(len(issues), 1)
        self.assertIs(issues[0].severity, Severity.WARNING)

    def test_optional_nested_object_does_not_make_child_absence_unconditional(self):
        child = self.dto([self.field(required_on_input=True)], name="example.Child")
        schema = {
            "type": "object",
            "properties": {
                "child": {"type": "object", "properties": {}, "additionalProperties": False}
            },
        }
        for required, nullable, expected in (
            (False, False, Severity.WARNING),
            (True, False, Severity.ERROR),
            (True, True, Severity.WARNING),
        ):
            with self.subTest(required=required, nullable=nullable):
                value = {
                    **schema,
                    "properties": {
                        "child": {**schema["properties"]["child"], "nullable": nullable}
                    },
                    "required": ["child"] if required else [],
                }
                issues, _ = self.compare(
                    [self.field("child", "example.Child")], value, other_dtos=(child,)
                )
                self.assertEqual(len(issues), 1)
                self.assertIs(issues[0].severity, expected)
                self.assertIn("child.value", issues[0].message)

    def test_nullable_root_does_not_guarantee_required_record_object_is_present(self):
        issues, _ = self.compare(
            [self.field(required_on_input=True)],
            {"type": "object", "nullable": True, "properties": {}, "additionalProperties": False},
        )
        self.assertEqual(len(issues), 1)
        self.assertIs(issues[0].severity, Severity.WARNING)

    def test_unversioned_type_alternatives_remain_a_gap(self):
        issues, gaps = self.compare(
            [self.field()], self.object({"type": ["string", "null"]}), version=""
        )
        self.assertFalse(issues)
        self.assertTrue(gaps)

    def test_unversioned_null_type_does_not_establish_a_definite_rejection(self):
        issues, gaps = self.compare(
            [self.field(rejects_null=True)],
            self.object({"type": "null"}, required=True),
            version="",
        )
        self.assertFalse(issues)
        self.assertTrue(gaps)

    def test_ignore_unknown_annotation_requires_a_selected_serializer(self):
        dto = replace(
            self.dto([replace(self.field(), jackson=False)], ignores_unknown=True),
            serializer=SerializerKind.UNKNOWN,
        )
        schema = self.object({"type": "string"})
        schema["properties"]["unused"] = {"type": "integer"}
        issues, gaps = compare_wire(
            self.call, (dto,), schema, {"openapi": "3.0.3"}, SchemaDirection.RESPONSE
        )
        self.assertFalse(issues)
        self.assertTrue(any("extra" in gap.lower() for gap in gaps))

    def test_bounded_generated_schema_does_not_establish_presence_or_null_policy(self):
        dto = self.dto([self.field()])
        issues, gaps = compare_wire(
            self.call,
            (dto,),
            self.object({"type": "string"}, required=True),
            {"openapi": "3.0.3"},
            SchemaDirection.REQUEST,
            schema_policy_known=False,
        )
        self.assertFalse(issues)
        self.assertTrue(gaps)
        issues, _ = compare_wire(
            self.call,
            (dto,),
            self.object({"type": "boolean"}),
            {"openapi": "3.0.3"},
            SchemaDirection.REQUEST,
            schema_policy_known=False,
        )
        self.assertEqual(len(issues), 1)
        self.assertIs(issues[0].severity, Severity.ERROR)

    def test_openapi_31_null_unions_and_exact_null_are_version_sensitive(self):
        field = self.field(rejects_null=True)
        for kind, expected in ((["string", "null"], Severity.WARNING), ("null", Severity.ERROR)):
            with self.subTest(kind=kind):
                issues, _ = self.compare(
                    [field], self.object({"type": kind}, required=True), version="3.1.0"
                )
                self.assertEqual(len(issues), 1)
                self.assertIs(issues[0].severity, expected)
        issues, _ = self.compare([field], self.object({"type": "null"}), version="3.1.0")
        self.assertEqual(len(issues), 1)
        self.assertIs(issues[0].severity, Severity.WARNING)
        issues, _ = self.compare(
            [self.field()],
            self.object({"type": "string", "nullable": True}),
            request=True,
            version="3.1.0",
        )
        self.assertEqual(len(issues), 1)
        self.assertIs(issues[0].severity, Severity.WARNING)

    def test_malformed_or_unmodeled_null_alternatives_abstain(self):
        for version, value in (
            ("3.0.3", {"type": "null"}),
            ("3.0.3", {"type": "string", "nullable": "true"}),
            ("3.1.0", {"type": ["string", "integer", "null"]}),
            ("3.1.0", {"type": ["string", "string", "null"]}),
            ("3.1.0", {"type": ["string", 1]}),
        ):
            with self.subTest(version=version, value=value):
                issues, gaps = self.compare(
                    [self.field(rejects_null=True)],
                    self.object(value, required=True),
                    version=version,
                )
                self.assertFalse(issues)
                self.assertTrue(gaps)

    def test_reference_sibling_constraints_and_unknown_dialects_are_not_discarded(self):
        spec = {
            "openapi": "3.1.0",
            "components": {"schemas": {"MaybeNull": {"type": ["string", "null"]}}},
        }
        for value in (
            {"$ref": "#/components/schemas/MaybeNull", "not": {"type": "null"}},
            {"$schema": "https://example.invalid/custom-dialect", "type": ["string", "null"]},
        ):
            with self.subTest(value=value):
                issues, gaps = compare_wire(
                    self.call,
                    (self.dto([self.field(rejects_null=True)]),),
                    self.object(value, required=True),
                    spec,
                    SchemaDirection.RESPONSE,
                )
                self.assertFalse(issues)
                self.assertTrue(gaps)

    def test_proven_ignored_response_extras_and_direction_projection_stay_compatible(self):
        dto = self.dto([self.field()], ignores_unknown=True)
        schema = self.object({"type": "string"})
        schema["properties"]["unused"] = {"type": "integer"}
        issues, gaps = compare_wire(
            self.call, (dto,), schema, {"openapi": "3.0.3"}, SchemaDirection.RESPONSE
        )
        self.assertFalse(issues)
        self.assertFalse(any("extra" in gap.lower() for gap in gaps))
        for request, flag in ((True, "readOnly"), (False, "writeOnly")):
            with self.subTest(request=request):
                issues, _ = self.compare(
                    [self.field(required_on_input=True, rejects_null=True)],
                    self.object({"type": "string", "nullable": True, flag: True}, required=True),
                    request=request,
                )
                self.assertFalse(issues)

    def test_typed_request_and_response_results_preserve_warning_severity(self):
        from orchestrator.logical_analysis.contracts.dto_compatibility import compare_response

        dto = self.dto([self.field(rejects_null=True)])
        schema = self.object({"type": "string"}, required=True)
        requests, _ = compare_request(
            self.call,
            (dto,),
            {"requestBody": {"content": {"application/json": {"schema": schema}}}},
            {"openapi": "3.0.3"},
        )
        self.assertEqual(len(requests), 1)
        self.assertIs(requests[0].severity, Severity.WARNING)
        schema["properties"]["value"]["nullable"] = True
        responses, _ = compare_response(self.call, (dto,), (schema,), {"openapi": "3.0.3"})
        self.assertEqual(len(responses), 1)
        self.assertIs(responses[0].severity, Severity.WARNING)

    def test_portable_presence_metadata_requires_explicit_booleans_or_unknowns(self):
        value = json.loads(json.dumps(asdict(self.field())))
        self.assertFalse(JavaField.parse(value).required_on_input)
        for key in ("omit_null", "rejects_null", "required_on_input"):
            for invalid in ("false", 0, [], {}):
                with self.subTest(key=key, invalid=invalid), self.assertRaises(ValueError):
                    JavaField.parse(value | {key: invalid})
            with self.subTest(missing=key), self.assertRaises(ValueError):
                JavaField.parse({name: item for name, item in value.items() if name != key})
