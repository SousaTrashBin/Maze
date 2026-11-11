"""Provider facts retain source ownership, uncertainty and independent documentation."""

import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.contracts.generation import GenerationSelection
from orchestrator.core.integrations.autooas import generate_autooas
from orchestrator.logical_analysis.contracts.provider_spec_drift import ProviderSpecDriftValidator
from orchestrator.logical_analysis.contracts.rest_compatibility import RestCompatibilityValidator
from orchestrator.pipeline.ingestion import build_application_model
from tests.support.applications import autooas_subject
from tests.support.paths import PROJECT_ROOT


class ProviderPolicyTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self, base):
        target = base / "source"
        shutil.copytree(
            PROJECT_ROOT / "tests/fixtures/labeled/integrations/spring-stale-clean", target
        )
        return target

    async def test_controller_without_operations_is_unknown_without_required_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory).resolve() / "source"
            autooas_subject(target)
            source = target / "spring/src/main/java/example/Resource.java"
            source.write_text(
                "package example; @org.springframework.web.bind.annotation.RestController public class Resource {}\n"
            )
            model = await build_application_model(target)
            self.assertFalse(
                any(
                    issue.reason.value == "MISSING_GENERATION_INPUT"
                    for issue in model.contract_coverage
                )
            )
            self.assertTrue(
                any(
                    issue.file == source.relative_to(target).as_posix()
                    and "operations" in issue.detail
                    for issue in model.contract_coverage
                )
            )
            result = await ProviderSpecDriftValidator().validate(model)
            self.assertIsNone(result.failure_reason)
            self.assertTrue(result.coverage)

    async def test_selected_source_contracts_keep_independent_documentation(self):
        with tempfile.TemporaryDirectory() as directory:
            target = self.fixture(Path(directory).resolve())
            model = await build_application_model(
                target, deployment_context=target / "context.json"
            )
            self.assertTrue(model.generated_contracts, model.provider_failure)
            self.assertTrue(
                all(
                    contract.selection is GenerationSelection.DEPLOYMENT
                    for contract in model.generated_contracts
                )
            )
            generated = next(
                contract for contract in model.generated_contracts if contract.service == "producer"
            )
            declared = next(
                contract for contract in model.contracts if contract.service == "producer"
            )
            self.assertIn("/items", generated.decode()["paths"])
            self.assertIn("/legacy", declared.decode()["paths"])
            self.assertTrue(
                any("/api/items" in endpoint.paths for endpoint in model.provider_endpoints)
            )
            shutil.rmtree(target)
            result = await RestCompatibilityValidator().validate(model)
            self.assertFalse(result.violations)

    async def test_forged_operation_source_method_is_rejected_during_ingestion(self):
        with tempfile.TemporaryDirectory() as directory:
            target = self.fixture(Path(directory).resolve())
            document = await generate_autooas(
                target, ("producer/src/main/java",), "spring", "/api", "prod"
            )
            operation = document.operations[0]
            for field, value in (
                ("line", 1),
                ("declaring_type", "example.Forged"),
                ("method_signature", "absent()"),
                ("method_signature", "get(java.lang.String)"),
            ):
                with self.subTest(field=field, value=value):
                    damaged = replace(document, operations=(replace(operation, **{field: value}),))
                    with patch(
                        "orchestrator.core.contracts.generation.generate_autooas_batch",
                        return_value=(damaged,),
                    ):
                        model = await build_application_model(
                            target, deployment_context=target / "context.json"
                        )
                    self.assertFalse(model.generated_contracts)
                    self.assertIn("qualified source method", model.provider_failure)

    async def test_unknown_prefix_retains_gap_without_fabricating_provider_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            target = self.fixture(Path(directory).resolve())
            config = target / "producer/src/main/resources/application.properties"
            config.write_text(
                config.read_text() + "\nserver.servlet.context-path=${UNKNOWN_PREFIX:/wrong}\n"
            )
            model = await build_application_model(
                target, deployment_context=target / "context.json"
            )
            self.assertFalse(model.generated_contracts)
            self.assertTrue(
                any("prefix is unresolved" in issue.detail for issue in model.contract_coverage)
            )

    async def test_provider_selection_reuses_inventory_and_final_configuration_once(self):
        from orchestrator.core.contracts.generation import selected_generation_requests

        with tempfile.TemporaryDirectory() as directory:
            target = self.fixture(Path(directory).resolve())
            selections = []

            def select(root, services, cache, **kwargs):
                self.assertIn("inventory", kwargs)
                self.assertIs(kwargs["inventory"], cache.inventories[root])
                self.assertIn("configuration", kwargs)
                with (
                    patch(
                        "orchestrator.core.discovery.inventory.project_inventory",
                        side_effect=AssertionError("No provider discovery"),
                    ),
                    patch(
                        "orchestrator.core.discovery.config.read_config",
                        side_effect=AssertionError("Use selected configuration"),
                    ),
                ):
                    result = selected_generation_requests(root, services, cache, **kwargs)
                selections.append((kwargs["configuration"], result))
                return result

            with patch(
                "orchestrator.pipeline.ingestion.selected_generation_requests",
                side_effect=select,
            ):
                model = await build_application_model(
                    target, deployment_context=target / "context.json"
                )
            self.assertEqual(len(selections), 1)
            configuration, (_, requests, _) = selections[0]
            self.assertEqual(configuration, model.configuration)
            with self.assertRaises(TypeError):
                model.configuration["producer"]["server.servlet.context-path"] = "/changed"
            self.assertTrue(model.generated_contracts, model.provider_failure)
            request = next(r for r in requests if r.service == "producer")
            self.assertEqual(
                (request.framework, request.context_path, request.profile),
                ("spring", "/api", "prod"),
            )
            owned = next(i.sources for i in model.java_inputs if i.service == request.service)
            self.assertEqual(request.sources, tuple(i.path for i in owned))
