"""Default provider ownership uses real generation and reviewed inputs."""

import json
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.contracts.generation import ContractSource, GenerationSelection
from orchestrator.core.discovery.deployment import load_context
from orchestrator.core.results import AnalysisStatus
from orchestrator.logical_analysis.contracts.api_versioning import ApiVersioningValidator
from orchestrator.logical_analysis.contracts.openapi_diff import OpenApiDiffValidator
from orchestrator.logical_analysis.contracts.provider_spec_drift import ProviderSpecDriftValidator
from orchestrator.logical_analysis.contracts.rest_compatibility import RestCompatibilityValidator
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support.applications import autooas_subject
from tests.support.paths import PROJECT_ROOT


class ProviderPolicyTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self, base):
        target = base / "source"
        shutil.copytree(
            PROJECT_ROOT / "tests/fixtures/labeled/integrations/spring-stale-clean", target
        )
        return target

    async def test_controller_stereotype_without_operations_is_unknown_not_missing_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory).resolve() / "source"
            manifest = autooas_subject(target)
            source = target / "spring/src/main/java/example/Resource.java"
            source.write_text(
                "package example; @org.springframework.web.bind.annotation.RestController public class Resource {}\n"
            )
            selection = json.loads(manifest.read_text())
            del selection["services"]["spring"]
            manifest.write_text(json.dumps(selection))
            prepared = await prepare(target, generation_manifest=manifest)
            gaps = prepared.model.contract_coverage
            self.assertFalse(any(c.reason.value == "MISSING_GENERATION_INPUT" for c in gaps))
            self.assertTrue(
                any(
                    c.file == source.relative_to(target).as_posix() and "operations" in c.detail
                    for c in gaps
                )
            )
            report = await ProviderSpecDriftValidator().validate_context(
                prepared.analysis_context()
            )
            self.assertIsNone(report.failure_reason)
            self.assertTrue(report.coverage)

    async def test_annotated_method_locations_survive_preparation_and_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            target = base / "source"
            manifest = autooas_subject(target)
            sources = {}
            for framework in ("spring", "quarkus"):
                imports, controller, annotations = (
                    (
                        "org.springframework.web.bind.annotation.*",
                        "@RestController",
                        '@GetMapping(\nvalue = "/items",\nproduces = "application/json")',
                    )
                    if framework == "spring"
                    else (
                        "jakarta.ws.rs.*",
                        '@Path("/")',
                        '@GET\n@Path("/items")\n@Produces(\n"application/json")',
                    )
                )
                source = (
                    f"package example; import {imports};\n"
                    f"{controller}\n"
                    "public class Resource {\n"
                    f"{annotations}\n"
                    '@SuppressWarnings({"unused", "unchecked"})\n'
                    "// The annotations, return type and name occupy different lines.\n"
                    "public String\n"
                    "get() {\n"
                    'throw new AssertionError("Target must not execute");\n'
                    "}\n"
                    'public String other() { return "other"; }\n}\n'
                )
                sources[framework] = source.splitlines()
                (target / framework / "src/main/java/example/Resource.java").write_text(source)

            prepared = await prepare(target, generation_manifest=manifest)
            self.assertEqual({c.service for c in prepared.model.generated_contracts}, set(sources))
            for contract in prepared.model.generated_contracts:
                lines = sources[contract.service]
                operation = contract.operations[0]
                self.assertEqual(operation.method_signature, "get()")
                annotation = "@GetMapping(" if contract.service == "spring" else "@GET"
                self.assertEqual(operation.line, lines.index(annotation) + 1)
                for marker in (
                    "get() {",
                    "public String",
                    'throw new AssertionError("Target must not execute");',
                    'public String other() { return "other"; }',
                ):
                    with self.subTest(service=contract.service, forged_location=marker):
                        damaged = replace(
                            contract,
                            operations=(replace(operation, line=lines.index(marker) + 1),),
                        )
                        forged = replace(
                            prepared,
                            model=replace(
                                prepared.model,
                                generated_contracts=tuple(
                                    damaged if c.service == contract.service else c
                                    for c in prepared.model.generated_contracts
                                ),
                            ),
                        )
                        with self.assertRaisesRegex(ValueError, "qualified source method"):
                            forged.verify()
                        forged.save(base / "forged.json")
                        with self.assertRaisesRegex(ValueError, "qualified source method"):
                            PreparedAnalysis.load(base / "forged.json", target)

            prepared.save(base / "prepared.json")
            loaded = PreparedAnalysis.load(base / "prepared.json", target)
            self.assertEqual(loaded.preparation_fingerprint, prepared.preparation_fingerprint)
            prepared.save(base / "prepared")
            shutil.copytree(target, base / "relocated")
            relocated = PreparedAnalysis.load(base / "prepared", base / "relocated")
            self.assertEqual(
                relocated.model.generated_contracts, prepared.model.generated_contracts
            )
            self.assertEqual(relocated.preparation_fingerprint, prepared.preparation_fingerprint)

    async def test_generated_inherited_operation_drift_uses_engine_source_witness(self):
        with tempfile.TemporaryDirectory() as directory:
            target = self.fixture(Path(directory).resolve())
            sources = target / "producer/src/main/java/example"
            (sources / "Provider.java").write_text(
                "package example; import org.springframework.web.bind.annotation.RestController;\n"
                "@RestController public class Provider extends Base {}\n"
            )
            (sources / "Base.java").write_text(
                "package example; import org.springframework.web.bind.annotation.GetMapping;\n"
                "public class Base {\n"
                '@GetMapping("/items") public String get() { return "value"; }\n}\n'
            )
            prepared = await prepare(
                target,
                deployment_manifest=target / "context.json",
                contract_source=ContractSource.GENERATED,
            )
            self.assertFalse(prepared.model.rest.endpoints)
            generated = prepared.model.generated_contracts[0]
            self.assertEqual(generated.operations[0].declaring_type, "example.Base")
            result = await ProviderSpecDriftValidator().validate_context(
                prepared.analysis_context()
            )
            self.assertEqual(len(result.violations), 1)
            self.assertEqual(result.violations[0].file, "producer/src/main/java/example/Base.java")
            self.assertIn("/api/items", result.violations[0].issue)
            bundle = target.parent / "prepared"
            prepared.save(bundle)
            loaded = PreparedAnalysis.load(bundle, target)
            replay = await ProviderSpecDriftValidator().validate_context(loaded.analysis_context())
            self.assertEqual(replay.violations, result.violations)

    async def test_reviewed_deployment_derives_autooas_and_replaces_stale_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            target = self.fixture(base)
            prepared = await prepare(target, deployment_manifest=target / "context.json")
            self.assertTrue(prepared.model.generated_contracts)
            self.assertTrue(
                all(
                    c.selection is GenerationSelection.DEPLOYMENT
                    for c in prepared.model.generated_contracts
                )
            )
            context = prepared.analysis_context()
            self.assertIn("/items", context.contracts(target).specs["producer"]["paths"])
            self.assertNotIn("/legacy", context.contracts(target).specs["producer"]["paths"])
            inventory = await context.provider_inventory()
            self.assertTrue(any("/api/items" in e.paths for e in inventory))
            result = await RestCompatibilityValidator().validate_context(context)
            self.assertFalse(result.violations)
            declared = replace(prepared, contract_source=ContractSource.DECLARED)
            self.assertIn(
                "/legacy", declared.analysis_context().contracts(target).specs["producer"]["paths"]
            )
            prepared.save(base / "prepared")
            shutil.copytree(target, base / "relocated")
            loaded = PreparedAnalysis.load(base / "prepared", base / "relocated")
            self.assertEqual(loaded.preparation_fingerprint, prepared.preparation_fingerprint)
            self.assertEqual(await loaded.analysis_context().provider_inventory(), inventory)
            damaged = replace(loaded.model.generated_contracts[0], operations=())
            with self.assertRaises(ValueError):
                replace(
                    loaded, model=replace(loaded.model, generated_contracts=(damaged,))
                ).verify()

    async def test_missing_selections_preserve_documentation_findings_with_gaps(self):
        with tempfile.TemporaryDirectory() as directory:
            target = self.fixture(Path(directory).resolve())
            context = AnalysisContext(ExtractionCache(target))
            result = await RestCompatibilityValidator().validate_context(context)
            self.assertTrue(result.violations)
            self.assertIs(result.status, AnalysisStatus.INCOMPLETE)
            self.assertTrue(result.failure_reason)
            self.assertTrue(any("requires reviewed" in c.detail for c in result.coverage))
            self.assertFalse(context.generated_contracts)
            native = AnalysisContext(ExtractionCache(target, extraction_mode=ExtractionMode.NATIVE))
            native_result = await RestCompatibilityValidator().validate_context(native)
            self.assertTrue(native_result.violations)
            self.assertIs(native_result.status, AnalysisStatus.FAILED)
            self.assertFalse(any("AutoOAS requires" in c.detail for c in native_result.coverage))

            declared = target / "producer/openapi.json"
            schema = json.loads(declared.read_text())
            schema["paths"]["/items"] = schema["paths"].pop("/legacy")
            declared.write_text(json.dumps(schema))
            compatible = AnalysisContext(ExtractionCache(target))
            result = await RestCompatibilityValidator().validate_context(compatible)
            self.assertFalse(result.violations)
            self.assertIs(result.status, AnalysisStatus.INCOMPLETE)
            versioning = await ApiVersioningValidator().validate_context(compatible)
            self.assertTrue(versioning.violations)
            self.assertIs(versioning.status, AnalysisStatus.INCOMPLETE)
            baseline = target.parent / "baseline"
            shutil.copytree(target, baseline)
            evolution = await OpenApiDiffValidator(baseline).validate_context(compatible)
            self.assertFalse(evolution.violations)
            self.assertIs(evolution.status, AnalysisStatus.INCOMPLETE)

    async def test_forged_operation_method_owner_signature_and_line_are_rejected_on_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            target = self.fixture(base)
            prepared = await prepare(target, deployment_manifest=target / "context.json")
            contract = prepared.model.generated_contracts[0]
            operation = contract.operations[0]
            for field, value in (
                ("line", 1),
                ("declaring_type", "example.Forged"),
                ("method_signature", "absent()"),
                ("method_signature", "get(java.lang.String)"),
            ):
                with self.subTest(field=field, value=value):
                    forged = replace(
                        prepared,
                        model=replace(
                            prepared.model,
                            generated_contracts=(
                                replace(
                                    contract, operations=(replace(operation, **{field: value}),)
                                ),
                            ),
                        ),
                    )
                    with self.assertRaisesRegex(ValueError, "qualified source method"):
                        forged.verify()
                    bundle = base / "forged.json"
                    forged.save(bundle)
                    with self.assertRaisesRegex(ValueError, "qualified source method"):
                        PreparedAnalysis.load(bundle, target)

    async def test_direct_and_staged_generation_reject_profile_and_prefix_disagreement(self):
        with tempfile.TemporaryDirectory() as directory:
            target = self.fixture(Path(directory).resolve())
            manifest = target / "generation.json"
            original = json.loads(manifest.read_text())
            for field, value in (("profile", "dev"), ("context_path", "/wrong")):
                with self.subTest(field=field):
                    data = json.loads(json.dumps(original))
                    data["services"]["producer"][field] = value
                    manifest.write_text(json.dumps(data))
                    context = AnalysisContext(
                        ExtractionCache(
                            target,
                            generation_manifest=manifest,
                            deployment_context=load_context(target, target / "context.json"),
                        )
                    )
                    with self.assertRaisesRegex(ValueError, "disagree"):
                        await context.ensure_providers()
                    self.assertFalse(context.generated_contracts)
                    with self.assertRaisesRegex(ValueError, "disagree"):
                        await prepare(
                            target,
                            generation_manifest=manifest,
                            deployment_manifest=target / "context.json",
                        )

    async def test_omitted_environment_prefix_does_not_become_framework_default(self):
        with tempfile.TemporaryDirectory() as directory:
            target = self.fixture(Path(directory).resolve())
            config = target / "producer/src/main/resources/application.properties"
            config.write_text(
                config.read_text() + "\nserver.servlet.context-path=${UNKNOWN_PREFIX:/wrong}\n"
            )
            prepared = await prepare(target, deployment_manifest=target / "context.json")
            self.assertFalse(prepared.model.generated_contracts)
            self.assertTrue(
                any("prefix is unresolved" in c.detail for c in prepared.model.contract_coverage)
            )
