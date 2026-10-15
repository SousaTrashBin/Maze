"""Drift abstains on negative or ambiguous evidence and validates owned inputs."""

import unittest
from dataclasses import replace
from pathlib import Path

from orchestrator.core.analysis.cache import ExtractionCache, extraction_scope
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.application import ApplicationModel, ContractDocument
from orchestrator.core.communication.http import RestExtraction
from orchestrator.core.contracts.generation import (
    GeneratedContract,
    GenerationEngine,
    GenerationInput,
)
from orchestrator.core.contracts.protobuf import ProtoBundle
from orchestrator.core.java.models import JavaEndpoint
from orchestrator.logical_analysis.contracts.provider_spec_drift import (
    ProviderSpecDriftValidator,
)


class ProviderDriftTests(unittest.IsolatedAsyncioTestCase):
    async def test_positive_evidence_and_unsupported_inputs(self):
        root = Path("/tmp/maze-drift-unit").resolve()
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
        )
        endpoint = JavaEndpoint(
            "producer", "producer/src/Provider.java", 5, ("/items",), False, False, methods=("GET",)
        )
        for variant in (
            "positive",
            "ambiguous",
            "external-ref",
            "unwitnessed",
            "smallrye",
            "duplicate",
            "malformed",
            "trailing-slash",
            "wrong-method",
        ):
            declared = spec
            contract = generated
            if variant == "ambiguous":
                declared = spec | {"paths": {"/{id}": {"get": {}}, "/{key}": {"get": {}}}}
            elif variant == "external-ref":
                declared = spec | {"paths": {"/items": {"$ref": "https://example.invalid/spec"}}}
            elif variant == "smallrye":
                contract = replace(generated, engine=GenerationEngine.SMALLRYE)
            elif variant == "malformed":
                declared = spec | {"paths": {"bad": {"get": {}}}}
            elif variant == "trailing-slash":
                declared = spec | {"paths": {"/items/": {"get": {}}}}
            cache = ExtractionCache(
                root, providers_ready=True, extraction_mode=ExtractionMode.NATIVE
            )
            cache.generated_contracts = (contract,)
            document = ContractDocument.from_schema(
                "producer", declared, ("producer/openapi.json",)
            )
            cache.declared_contracts = (
                (document, document) if variant == "duplicate" else (document,)
            )
            cache.rest = RestExtraction(
                (),
                endpoints=()
                if variant == "unwitnessed"
                else (
                    replace(endpoint, methods=("POST",)) if variant == "wrong-method" else endpoint,
                ),
            )
            with self.subTest(variant=variant), extraction_scope(cache):
                context = AnalysisContext(
                    cache,
                    model=ApplicationModel(
                        services=(),
                        calls=(),
                        contracts=cache.declared_contracts,
                        modules=(),
                        rest=cache.rest,
                        protobuf=ProtoBundle((), (), False),
                        generated_contracts=(contract,),
                    ),
                )
                if variant in {"duplicate", "malformed"}:
                    with self.assertRaises(ValueError):
                        await ProviderSpecDriftValidator().validate_context(context)
                    continue
                result = await ProviderSpecDriftValidator().validate_context(context)
                self.assertEqual(
                    len(result.violations), int(variant in {"positive", "trailing-slash"})
                )
                self.assertTrue(result.coverage)
                self.assertIsNone(result.failure_reason)

    async def test_equivalent_parameters_local_refs_and_server_bases(self):
        from orchestrator.logical_analysis.contracts.provider_spec_drift import _inventory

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

    async def test_missing_preparation_is_explicitly_skipped(self):
        result = await ProviderSpecDriftValidator().validate(Path("/tmp"))
        self.assertIsNotNone(result.skipped_reason)
