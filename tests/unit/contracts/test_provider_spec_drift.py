"""Source provider drift requires owned, independent and unambiguous declarations."""

import unittest
from dataclasses import replace

from orchestrator.core.application import ContractDocument
from orchestrator.core.communication.http import RestExtraction
from orchestrator.core.contracts.generation import (
    GeneratedContract,
    GenerationEngine,
    GenerationInput,
)
from orchestrator.core.evidence import EvidenceOrigin, EvidenceWitness
from orchestrator.core.integrations.autooas import AutoOasOperation
from orchestrator.core.java.models import JavaEndpoint
from orchestrator.logical_analysis.contracts.provider_spec_drift import (
    ProviderSpecDriftValidator,
    _inventory,
)
from tests.support.models import application_model


class ProviderDriftTests(unittest.IsolatedAsyncioTestCase):
    def model(self):
        spec = {"openapi": "3.0.3", "info": {"title": "p", "version": "1"}, "paths": {}}
        generated = GeneratedContract(
            service="producer",
            framework="spring",
            document=ContractDocument.from_schema(
                "producer", spec | {"paths": {"/items": {"get": {}}}}
            ).document,
            inputs=(GenerationInput("producer/src", "a" * 64),),
            manifest=GenerationInput("generation.json", "b" * 64),
            preparation="Source-only",
            context_path="/",
            generator="autooas-test",
            engine=GenerationEngine.AUTOOAS,
            operations=(
                AutoOasOperation(
                    "/items", "GET", "producer/src/Provider.java", 5, "sample.Provider", "items()"
                ),
            ),
        )
        endpoint = JavaEndpoint(
            "producer", "producer/src/Provider.java", 5, ("/items",), False, False, methods=("GET",)
        )
        return application_model(
            contracts=(ContractDocument.from_schema("producer", spec, ("producer/openapi.json",)),),
            generated_contracts=(generated,),
            rest=RestExtraction((), endpoints=(endpoint,)),
            source_files={"producer/src/Provider.java": "\n\n\n\nString items() {}\n"},
        )

    async def test_owned_source_operation_missing_from_documentation_is_reported(self):
        result = await ProviderSpecDriftValidator().validate(self.model())
        self.assertEqual(len(result.violations), 1)
        self.assertEqual(result.violations[0].file, "producer/src/Provider.java")
        self.assertTrue(result.violations[0].presentation.sources)
        self.assertTrue(result.coverage)
        self.assertIsNone(result.failure_reason)

    async def test_undocumented_html_page_is_not_api_drift(self):
        model = self.model()
        page = replace(model.rest.endpoints[0], declared_media=("text/html",))
        result = await ProviderSpecDriftValidator().validate(
            replace(model, rest=RestExtraction((), endpoints=(page,)))
        )
        self.assertFalse(result.violations)

    async def test_ambiguous_external_or_missing_evidence_abstains(self):
        base = self.model()
        for variant in (
            "ambiguous",
            "external-ref",
            "unwitnessed",
            "derived",
            "unsupported-source-route",
        ):
            model = base
            if variant in {"ambiguous", "external-ref"}:
                paths = (
                    {"/{id}": {"get": {}}, "/{key}": {"get": {}}}
                    if variant == "ambiguous"
                    else {"/items": {"$ref": "https://example.invalid/spec"}}
                )
                model = replace(
                    base, contracts=(ContractDocument.from_schema("producer", {"paths": paths}),)
                )
            elif variant == "unsupported-source-route":
                endpoint = replace(base.rest.endpoints[0], paths=("/items/{id:[0-9]+}",))
                model = replace(base, rest=replace(base.rest, endpoints=(endpoint,)))
            elif variant == "unwitnessed":
                model = replace(
                    base, generated_contracts=(replace(base.generated_contracts[0], operations=()),)
                )
            else:
                endpoint = replace(
                    base.rest.endpoints[0],
                    origin=EvidenceOrigin.GENERATED_DECLARATION,
                    witnesses=(EvidenceWitness("spec.yaml", 1, "generation input"),),
                )
                model = replace(base, rest=replace(base.rest, endpoints=(endpoint,)))
            with self.subTest(variant=variant):
                result = await ProviderSpecDriftValidator().validate(model)
                self.assertFalse(result.violations)
                self.assertTrue(result.coverage)

    async def test_duplicate_ownership_and_malformed_paths_fail(self):
        base = self.model()
        for model in (
            replace(base, contracts=base.contracts * 2),
            replace(
                base,
                contracts=(
                    ContractDocument.from_schema("producer", {"paths": {"bad": {"get": {}}}}),
                ),
            ),
        ):
            with self.assertRaises(ValueError):
                await ProviderSpecDriftValidator().validate(model)

    def test_equivalent_parameters_local_refs_and_server_bases(self):
        for path in ("/items/{id}", "/items/{key}"):
            spec = {
                "paths": {path: {"$ref": "#/components/pathItems/Items"}},
                "servers": [{"url": "https://example.invalid/api"}],
                "components": {"pathItems": {"Items": {"get": {}}}},
            }
            inventory, unknown = _inventory(spec)
            self.assertEqual(set(inventory), {("GET", "/api/items/{}")})
            self.assertFalse(unknown)
        for servers in ([{"url": "/{base}"}], [{"url": "/api"}, {"url": "/other"}]):
            self.assertTrue(_inventory({"paths": {"/items": {"get": {}}}, "servers": servers})[1])

    async def test_unavailable_provider_pairs_are_explicitly_skipped(self):
        result = await ProviderSpecDriftValidator().validate(application_model())
        self.assertIsNotNone(result.skipped_reason)
