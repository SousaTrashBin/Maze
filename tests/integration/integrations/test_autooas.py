"""Reuse the real AutoOAS fork for source-only Spring/Quarkus provider schemas."""

import asyncio
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.contracts.generation import (
    GenerationEngine,
    generate_contracts,
    generation_requests,
)
from orchestrator.core.discovery.services import discover_services
from orchestrator.core.integrations.autooas import (
    AutoOasInput,
    generate_autooas,
    generate_autooas_batch,
)
from orchestrator.core.source import source_identity as fingerprint
from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.execution import Execution, execution_scope
from orchestrator.core.tooling.toolchain import TOOLS, tool_command
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.ingestion import build_application_model
from orchestrator.pipeline.models import Pillar
from tests.support.applications import autooas_subject as subject
from tests.support.environment import tool_environment


class AutoOasIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_operations_keeps_the_next_provider_in_the_same_batch(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            subject(root)
            (root / "Plain.java").write_text("class Plain {}")
            with execution_scope(Execution(workers=1)):
                empty, provider = await generate_autooas_batch(
                    root,
                    (
                        AutoOasInput(("Plain.java",), "spring", "/", "default"),
                        AutoOasInput(("spring/src/main/java",), "spring", "/", "default"),
                    ),
                )
            self.assertIsNone(empty.document)
            self.assertEqual(empty.operations, ())
            self.assertTrue(
                any("no supported provider operations" in note for note in empty.coverage)
            )
            self.assertIsNotNone(provider.document)
            self.assertTrue(provider.operations)

    async def test_nested_schema_unavailable_ancestor_keeps_localized_coverage(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            subject(root)
            source = root / "spring/src/main/java/example/Payload.java"
            source.write_text(
                "package example; public class Payload { public Nested child; "
                "public static class Nested extends missing.External { public String name; } }"
            )
            generated = await generate_autooas(
                root, ("spring/src/main/java",), "spring", "/", "default"
            )
            schemas = json.loads(generated.document)["components"]["schemas"]
            self.assertIn("child", schemas["Payload"]["properties"])
            self.assertIn("name", schemas["Nested"]["properties"])
            self.assertTrue(
                any(
                    "Unavailable schema ancestor" in gap
                    and "Nested" in gap
                    and "missing.External" in gap
                    for gap in generated.coverage
                )
            )

    async def test_unavailable_schema_ancestors_preserve_owned_fields_and_coverage(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            subject(root)
            for framework in ("spring", "quarkus"):
                source = root / framework / "src/main/java/example"
                for variant in ("direct", "recursive", "interface", "local"):
                    with self.subTest(framework=framework, variant=variant):
                        (source / "Parent.java").write_text(
                            "package example; public class Parent"
                            + (" extends missing.External" if variant == "recursive" else "")
                            + " { public String id; }\n"
                        )
                        (source / "Payload.java").write_text(
                            "package example; public interface Payload extends missing.External "
                            "{ String getName(); }\n"
                            if variant == "interface"
                            else "package example; public class Payload extends "
                            + ("missing.External" if variant == "direct" else "Parent")
                            + " { public String name; }\n"
                        )
                        generated = await generate_autooas(
                            root, (f"{framework}/src/main/java",), framework, "/", "default"
                        )
                        document = json.loads(generated.document)
                        self.assertIn("/items", document["paths"])
                        schemas = document["components"]["schemas"]
                        self.assertIn('"name"', json.dumps(schemas["Payload"]))
                        if variant in {"recursive", "local"}:
                            self.assertIn("allOf", schemas["Payload"])
                            self.assertIn("id", schemas["Parent"]["properties"])
                        coverage = " ".join(generated.coverage)
                        if variant == "local":
                            self.assertNotIn("Unavailable schema ancestor", coverage)
                        else:
                            self.assertIn("Unavailable schema ancestor", coverage)
                            self.assertIn("missing.External", coverage)
            self.assertFalse(list(root.rglob("*.class")))

    async def test_installed_provider_preserves_access_ignore_false_and_records(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            subject(root)
            for framework in ("spring", "quarkus"):
                source = root / framework / "src/main/java/example"
                (source / "Payload.java").write_text(
                    "package example; import com.fasterxml.jackson.annotation.*;\n"
                    "public class Payload {\n"
                    "@JsonProperty(access=JsonProperty.Access.READ_ONLY) public String id;\n"
                    "@JsonProperty(access=JsonProperty.Access.WRITE_ONLY) public String secret;\n"
                    "@JsonIgnore(false) public String visible;\n"
                    "@JsonIgnore public String hidden;\n"
                    "public java.util.List<Item> items; }\n"
                )
                (source / "Item.java").write_text(
                    "package example; import com.fasterxml.jackson.annotation.JsonProperty;\n"
                    'public record Item(@JsonProperty("wire_count") int count) {}\n'
                )
            before = fingerprint(root)
            for framework in ("spring", "quarkus"):
                with self.subTest(framework=framework):
                    generated = await generate_autooas(
                        root, (f"{framework}/src/main/java",), framework, "/", "default"
                    )
                    schemas = json.loads(generated.document)["components"]["schemas"]
                    fields = schemas["Payload"]["properties"]
                    self.assertIs(fields["id"].get("readOnly"), True)
                    self.assertIs(fields["secret"].get("writeOnly"), True)
                    self.assertIn("visible", fields)
                    self.assertNotIn("hidden", fields)
                    self.assertEqual(set(schemas["Item"]["properties"]), {"wire_count"})
            self.assertEqual(fingerprint(root), before)

    async def test_real_schemas_reuse_and_cross_service_feedback(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            base = Path(temporary).resolve()
            target = base / "source"
            subject(target)
            before = fingerprint(target)
            model = await build_application_model(target)
            self.assertEqual(fingerprint(target), before)
            self.assertIsNotNone(model.architecture)
            generated = model.generated_contracts
            self.assertEqual({contract.service for contract in generated}, {"spring", "quarkus"})
            for contract in generated:
                self.assertIs(contract.engine, GenerationEngine.AUTOOAS)
                self.assertTrue(contract.coverage)
                schemas = contract.decode()["components"]["schemas"]
                self.assertIn("items", schemas["Payload"]["properties"])
                self.assertIn("count", schemas["Item"]["properties"])
            quarkus = next(
                contract for contract in generated if contract.service == "quarkus"
            ).decode()
            self.assertEqual(quarkus["servers"], [{"url": "/edge/v1"}])
            self.assertEqual(
                quarkus["paths"]["/items"]["get"]["responses"]["200"]["content"][
                    "application/json"
                ]["schema"]["$ref"],
                "#/components/schemas/Payload",
            )
            self.assertTrue(any(contract.service == "spring" for contract in model.contracts))
            shutil.rmtree(target)
            with patch(
                "orchestrator.core.contracts.generation.generate_autooas_batch",
                side_effect=AssertionError("Analysis must use captured evidence"),
            ):
                report = await analyze(model, Pillar.LOGICAL)
            assert report.analysis is not None
            rest = next(
                result
                for result in report.analysis.results
                if result.check_id == "contract.rest_compatibility"
            )
            issues = " ".join(finding.issue for finding in rest.violations)
            self.assertIn("spring", issues)
            self.assertIn("quarkus", issues)
            self.assertIn("/missing", issues)
            self.assertTrue(any("AutoOAS" in issue.detail for issue in rest.coverage))

    async def test_invalid_source_ownership_failure_timeout_and_cancellation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            manifest = subject(root)
            identity, requests = generation_requests(root, discover_services(root), manifest)
            self.assertEqual(len(identity.sha256), 64)
            self.assertEqual({r.service for r in requests}, {"spring", "quarkus"})
            self.assertTrue(all(not r.dependencies for r in requests))
            config = json.loads(manifest.read_text())
            config["services"]["spring"]["sources"] = ["quarkus/src/main/java"]
            manifest.write_text(json.dumps(config))
            with self.assertRaises(ValueError):
                await generate_contracts(root, discover_services(root), manifest)
            (root / "spring/src/main/java/example/Resource.java").write_text(
                "class Broken { void bad( }"
            )
            with self.assertRaises(ScanError):
                await generate_autooas(root, ("spring/src/main/java",), "spring", "/", "default")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            subject(root)
            with patch("orchestrator.core.tooling.toolchain.TIMEOUT_SECONDS", 0.001):
                with self.assertRaises(TimeoutError):
                    await generate_autooas(
                        root, ("spring/src/main/java",), "spring", "/", "default"
                    )
            task = asyncio.create_task(
                generate_autooas(root, ("spring/src/main/java",), "spring", "/", "default")
            )
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

    async def test_installed_engine_source_classes_and_dependencies_are_bound(self):
        with tempfile.TemporaryDirectory() as temporary:
            tools = Path(temporary)
            shutil.copyfile(TOOLS / "installation.json", tools / "installation.json")
            shutil.copytree(TOOLS / "autooas", tools / "autooas")
            with patch("orchestrator.core.tooling.toolchain.TOOLS", tools):
                command = tool_command("autooas")
                self.assertEqual(command[-1], "at.aau.serg.parsers.MazeMain")
                for relative in (
                    "source/src/main/java/at/aau/serg/parsers/MazeMain.java",
                    "classes/at/aau/serg/parsers/MazeMain.class",
                    "lib/spoon-core-11.2.0.jar",
                ):
                    path = tools / "autooas" / relative
                    data = path.read_bytes()
                    path.write_bytes(data + b"changed")
                    with self.subTest(relative=relative), self.assertRaises(ScanError):
                        tool_command("autooas")
                    path.write_bytes(data)
                self.assertEqual(tool_command("autooas"), command)

    async def test_invocation_trust_is_reused_and_final_source_tamper_is_rejected(self):
        from orchestrator.core.tooling.execution import Execution, execution_scope
        from orchestrator.core.tooling.toolchain import source_tool_identity, verify_tools

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            subject(source)
            tools = root / ".tools"
            tools.mkdir()
            shutil.copyfile(TOOLS / "installation.json", tools / "installation.json")
            shutil.copytree(TOOLS / "autooas", tools / "autooas")
            execution = Execution()
            with (
                patch("orchestrator.core.tooling.toolchain.TOOLS", tools),
                patch(
                    "orchestrator.core.tooling.toolchain.source_tool_identity",
                    wraps=source_tool_identity,
                ) as identity,
            ):
                with execution_scope(execution):
                    first = await generate_autooas(
                        source, ("spring/src/main/java",), "spring", "/", "default"
                    )
                    second = await generate_autooas(
                        source, ("spring/src/main/java",), "spring", "/", "default"
                    )
                    self.assertEqual(first, second)
                    self.assertEqual(identity.call_count, 1)
                    verify_tools(execution)
                    self.assertEqual(identity.call_count, 2)
                    changed = (
                        tools / "autooas/source/src/main/java/at/aau/serg/parsers/MazeMain.java"
                    )
                    changed.write_bytes(
                        changed.read_bytes() + b"\n// tool changed during invocation\n"
                    )
                    with self.assertRaises(ScanError):
                        verify_tools(execution)
                with execution_scope(execution), self.assertRaises(ScanError):
                    tool_command("autooas")
