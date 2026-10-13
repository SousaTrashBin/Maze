"""Generated invariants for contract evidence and DTO compatibility."""

import unittest
from dataclasses import replace

from hypothesis import given, settings
from hypothesis import strategies as st

from orchestrator.core.application import ContractDocument
from orchestrator.core.communication.http import RestOperation
from orchestrator.core.contracts.oasdiff import require_internal_refs
from orchestrator.core.java.models import JavaDto, JavaField
from orchestrator.logical_analysis.contract_analysis.dto_compatibility import dto_response

JSON_VALUE = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(),
    lambda child: st.lists(child, max_size=4) | st.dictionaries(st.text(), child, max_size=4),
    max_leaves=15,
)


class ContractProperties(unittest.TestCase):
    @settings(max_examples=40, derandomize=True, deadline=None)
    @given(st.dictionaries(st.text(), JSON_VALUE, max_size=5))
    def test_contract_views_are_independent_and_lossless(self, schema):
        document = ContractDocument.from_schema("service", schema)
        view = document.decode()
        self.assertEqual(view, schema)
        view.clear()
        self.assertEqual(document.decode(), schema)

    @settings(max_examples=30, derandomize=True)
    @given(st.text(min_size=1).filter(lambda value: not value.startswith("#")))
    def test_external_references_are_rejected_at_any_depth(self, reference):
        with self.assertRaises(ValueError):
            require_internal_refs({"components": {"schemas": [{"$ref": reference}]}})

    @settings(max_examples=30, derandomize=True)
    @given(
        st.dictionaries(
            st.from_regex(r"[a-z]{1,12}", fullmatch=True).filter(lambda name: name != "amount"),
            st.sampled_from(["string", "integer", "boolean"]),
            max_size=8,
        )
    )
    def test_adding_unconsumed_response_fields_preserves_type_compatibility(self, extras):
        call = RestOperation(
            "consumer", "producer", "Client.java", 1, "GET", "/items", response_type="Item"
        )
        dto = JavaDto("consumer", "Item.java", 1, "Item", (JavaField("amount", "double", 1),))
        schema = {
            "type": "object",
            "required": ["amount"],
            "properties": {"amount": {"type": "integer"}},
        }
        self.assertEqual(dto_response(call, (dto,), (schema,), {})[0], ())
        schema["properties"].update({name: {"type": kind} for name, kind in extras.items()})
        self.assertEqual(dto_response(call, (dto,), (schema,), {})[0], ())
        self.assertTrue(
            dto_response(call, (replace(dto, limits=("Custom serializer",)),), (schema,), {})[1]
        )
