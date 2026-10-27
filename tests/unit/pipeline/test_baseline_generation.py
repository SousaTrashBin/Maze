"""Baseline generation selections and inventories remain bound on verification."""

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.application import ApplicationModel, ContractDocument
from orchestrator.core.communication.http import RestExtraction
from orchestrator.core.contracts.generation import (
    GeneratedContract,
    GenerationEngine,
    generation_requests,
    input_identity,
)
from orchestrator.core.contracts.protobuf import ProtoBundle
from orchestrator.core.discovery.services import discover_services
from orchestrator.core.tooling.toolchain import tool_versions
from orchestrator.pipeline.preparation.identity import fingerprint, rules_fingerprint
from orchestrator.pipeline.preparation.models import PreparedAnalysis


class BaselineGenerationTests(unittest.TestCase):
    def test_forged_selection_and_inventory_fail_verification(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            target, baseline = root / "current", root / "baseline"
            target.mkdir()
            producer = baseline / "producer"
            classes = producer / "classes"
            classes.mkdir(parents=True)
            (producer / "build.gradle").write_text("")
            (classes / "Provider.class").write_bytes(b"opaque bytecode identity fixture")
            manifest = baseline / "generation.json"
            manifest.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "services": {
                            "producer": {
                                "framework": "spring",
                                "classes": ["producer/classes"],
                                "preparation": "Already compiled inputs",
                                "context_path": "/",
                            }
                        },
                    }
                )
            )
            selection, _ = generation_requests(baseline, discover_services(baseline), manifest)
            contract = GeneratedContract(
                service="producer",
                framework="spring",
                document=ContractDocument.from_schema(
                    "producer",
                    {
                        "openapi": "3.0.3",
                        "paths": {"/items": {"get": {}}},
                    },
                ).document,
                inputs=(input_identity(baseline, "producer/classes"),),
                manifest=selection,
                preparation="Already compiled inputs",
                context_path="/",
                generator=dict(tool_versions())[GenerationEngine.SMALLRYE],
            )
            model = ApplicationModel(
                services=(),
                calls=(),
                contracts=(),
                modules=(),
                rest=RestExtraction(()),
                protobuf=ProtoBundle((), (), False),
                baseline_generated_contracts=(contract,),
            )
            prepared = PreparedAnalysis(
                cache=ExtractionCache(target, extraction_mode=ExtractionMode.NATIVE),
                model=model,
                affected=(),
                changes=None,
                source_fingerprint=fingerprint(target),
                baseline_fingerprint=fingerprint(baseline),
                rule_fingerprint=rules_fingerprint(),
                baseline=baseline,
                baseline_generation_manifest=manifest.name,
            )
            prepared.verify()
            for mutation, message in (
                ("missing-selection", "lacks a generation selection"),
                ("missing-provider", "inventory disagrees"),
                ("wrong-provider", "inventory disagrees"),
                ("duplicate-provider", "Duplicate generated contract owner"),
                ("changed-provenance", "provenance disagrees"),
            ):
                forged = prepared
                if mutation == "missing-selection":
                    forged = replace(prepared, baseline_generation_manifest=None)
                else:
                    contracts = {
                        "missing-provider": (),
                        "wrong-provider": (replace(contract, service="other"),),
                        "duplicate-provider": (contract, contract),
                        "changed-provenance": (replace(contract, context_path="/wrong"),),
                    }[mutation]
                    forged = replace(
                        prepared, model=replace(model, baseline_generated_contracts=contracts)
                    )
                with self.subTest(mutation=mutation), self.assertRaisesRegex(ValueError, message):
                    forged.verify()
