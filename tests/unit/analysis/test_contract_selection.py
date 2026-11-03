"""Contract selection preserves acquisition coverage and independent source origins."""

import json
import unittest
from collections import Counter

from orchestrator.core.analysis.contracts import contract_facts
from orchestrator.core.application import ContractDocument
from orchestrator.core.contracts.generation import (
    ContractSource,
    GeneratedContract,
    GenerationInput,
    generation_coverage,
)
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from tests.support.models import application_model


class ContractSelectionTests(unittest.TestCase):
    def generated(self, path="/source"):
        return GeneratedContract(
            "provider",
            "spring",
            json.dumps({"openapi": "3.0.3", "paths": {path: {"get": {}}}}),
            (),
            GenerationInput(".", "0" * 64),
            "Captured Java source",
            "/",
            "test",
        )

    def test_selection_preserves_coverage_multisets_without_synthesizing_issues(self):
        generated = self.generated()
        generation_gap = generation_coverage(generated)
        independent = CoverageIssue(
            CoverageReason.UNKNOWN_SCHEMA,
            "consumer/Client.java",
            3,
            "Independent request/response wire policy is unresolved.",
        )
        candidate = (generation_gap, independent, independent)
        baseline = (independent, generation_gap, independent)
        model = application_model(
            generated_contracts=(generated,),
            baseline_generated_contracts=(generated,),
            contract_coverage=candidate,
            baseline_contract_coverage=baseline,
        )
        for old, expected in ((False, candidate), (True, baseline)):
            for prefer_declared in (False, True):
                with self.subTest(baseline=old, prefer_declared=prefer_declared):
                    facts = contract_facts(model, baseline=old, prefer_declared=prefer_declared)
                    self.assertEqual(facts.coverage, expected)
                    self.assertEqual(Counter(facts.coverage), Counter(expected))
                    self.assertEqual(facts.coverage.count(generation_gap), 1)
                    self.assertEqual(facts.coverage.count(independent), 2)
        # A selector must not infer acquisition obligations from a supplied document.
        unacquired = application_model(
            generated_contracts=(generated,),
            baseline_generated_contracts=(generated,),
        )
        self.assertEqual(contract_facts(unacquired).coverage, ())
        self.assertEqual(contract_facts(unacquired, baseline=True).coverage, ())

    def test_declared_preference_and_generated_default_preserve_origins_and_copies(self):
        declared = ContractDocument.from_schema(
            "provider",
            {"openapi": "3.0.3", "paths": {"/docs": {"get": {}}}},
            ("provider/openapi.json",),
        )
        generated = self.generated()
        old_declared = ContractDocument.from_schema(
            "provider",
            {"openapi": "3.0.3", "paths": {"/old-docs": {"get": {}}}},
            ("provider/old-openapi.json",),
        )
        old_generated = self.generated("/old-source")
        model = application_model(
            contracts=(declared,),
            generated_contracts=(generated,),
            baseline_contracts=(old_declared,),
            baseline_generated_contracts=(old_generated,),
        )
        for old, doc_path, source_path, file in (
            (False, "/docs", "/source", "provider/openapi.json"),
            (True, "/old-docs", "/old-source", "provider/old-openapi.json"),
        ):
            with self.subTest(baseline=old):
                documented = contract_facts(model, baseline=old, prefer_declared=True)
                recovered = contract_facts(model, baseline=old)
                self.assertEqual(set(documented.specs["provider"]["paths"]), {doc_path})
                self.assertEqual(set(recovered.specs["provider"]["paths"]), {source_path})
                self.assertIs(documented.selections[0].source, ContractSource.DECLARED)
                self.assertIs(recovered.selections[0].source, ContractSource.GENERATED)
                self.assertEqual(documented.paths["provider"], (file,))
                self.assertEqual(recovered.paths["provider"], ())
                documented.specs["provider"].clear()
                recovered.specs["provider"].clear()
                self.assertEqual(
                    set(
                        contract_facts(model, baseline=old, prefer_declared=True).specs["provider"][
                            "paths"
                        ]
                    ),
                    {doc_path},
                )
                self.assertEqual(
                    set(contract_facts(model, baseline=old).specs["provider"]["paths"]),
                    {source_path},
                )
