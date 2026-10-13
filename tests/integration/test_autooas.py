"""Reuse the real AutoOAS fork for source-only Spring/Quarkus provider schemas."""

import asyncio
import json
import os
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.contracts.generation import (
    ContractSource,
    GenerationEngine,
    generate_contracts,
)
from orchestrator.core.discovery.services import discover_services
from orchestrator.core.integrations.autooas import generate_autooas
from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.toolchain import TOOLS, tool_command
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.models import Pillar
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.identity import fingerprint
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support import tool_environment


def subject(root):
    for name in ("consumer", "spring", "quarkus"):
        directory = root / name
        java = directory / "src/main/java/example"
        resources = directory / "src/main/resources"
        java.mkdir(parents=True)
        resources.mkdir(parents=True)
        (directory / "pom.xml").write_text(
            '<project xmlns="http://maven.apache.org/POM/4.0.0">'
            f"<modelVersion>4.0.0</modelVersion><artifactId>{name}</artifactId></project>"
        )
        (resources / "application.properties").write_text(
            f"{'quarkus' if name == 'quarkus' else 'spring'}.application.name={name}\n"
        )
        (directory / "gradlew").write_text("#!/bin/sh\nexit 71\n")
        if name == "consumer":
            (java / "Client.java").write_text(
                "package example;\n"
                "import org.springframework.web.client.RestTemplate;\n"
                "class Client { void call(RestTemplate rest) {\n"
                'rest.getForObject("http://spring/edge/missing", String.class);\n'
                'rest.getForObject("http://quarkus/edge/v1/missing", String.class);\n'
                "} }\n"
            )
            continue
        (java / "Payload.java").write_text(
            "package example; import java.util.List;\n"
            "public class Payload {\n"
            'static { throwIfExecuted(); } static void throwIfExecuted() { throw new AssertionError("target executed"); }\n'
            "public String name; public List<Item> items; }\n"
        )
        (java / "Item.java").write_text(
            "package example; public class Item { public int count; }\n"
        )
        if name == "spring":
            source = (
                "package example; import org.springframework.web.bind.annotation.*;\n"
                '@RestController @RequestMapping("/items") public class Resource {\n'
                '@PostMapping(consumes="application/json", produces="application/json")\n'
                "public Payload create(@RequestBody Payload input) { return input; } }\n"
            )
        else:
            source = (
                "package example; import jakarta.ws.rs.*;\n"
                "import io.smallrye.mutiny.Uni;\n"
                "import org.jboss.resteasy.reactive.RestResponse;\n"
                '@Path("/items") @Produces("application/json") public class Resource {\n'
                "@GET public Uni<RestResponse<Payload>> get() { return null; } }\n"
            )
            (java / "RestApplication.java").write_text(
                "package example; import jakarta.ws.rs.ApplicationPath;\n"
                "import jakarta.ws.rs.core.Application;\n"
                '@ApplicationPath("/v1") public class RestApplication extends Application {}\n'
            )
        (java / "Resource.java").write_text(source)
    # Declared evidence is retained even when generated evidence is selected.
    (root / "spring/openapi.json").write_text(
        json.dumps(
            {
                "openapi": "3.0.3",
                "info": {"title": "Declared", "version": "1"},
                "paths": {"/legacy": {"get": {"responses": {"200": {"description": "OK"}}}}},
            }
        )
    )
    manifest = root / "generation.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "services": {
                    name: {
                        "generator": "autooas",
                        "framework": name,
                        "sources": [f"{name}/src/main/java"],
                        "preparation": "Explicit source roots; no target build or application execution",
                        "context_path": "/edge",
                        "profile": "default",
                    }
                    for name in ("spring", "quarkus")
                },
            }
        )
    )
    return manifest


class AutoOasIntegrationTests(unittest.IsolatedAsyncioTestCase):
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
            manifest = subject(target)
            before = fingerprint(target)
            prepared = await prepare(
                target,
                generation_manifest=manifest,
                contract_source=ContractSource.GENERATED,
                use_code2dfd=True,
            )
            self.assertEqual(fingerprint(target), before)
            self.assertIsNotNone(prepared.model.architecture)
            generated = prepared.model.generated_contracts
            self.assertEqual({c.service for c in generated}, {"spring", "quarkus"})
            for contract in generated:
                self.assertIs(contract.engine, GenerationEngine.AUTOOAS)
                self.assertTrue(contract.coverage)
                schemas = contract.decode()["components"]["schemas"]
                self.assertIn("items", schemas["Payload"]["properties"])
                self.assertIn("count", schemas["Item"]["properties"])
            quarkus = next(c for c in generated if c.service == "quarkus").decode()
            self.assertEqual(quarkus["servers"], [{"url": "/edge/v1"}])
            response = quarkus["paths"]["/items"]["get"]["responses"]["200"]
            self.assertEqual(
                response["content"]["application/json"]["schema"]["$ref"],
                "#/components/schemas/Payload",
            )
            self.assertTrue(any(c.service == "spring" for c in prepared.model.contracts))
            selected = prepared.validator_cache().specs[target]["spring"]["paths"]
            self.assertIn("/items", selected)
            self.assertNotIn("/legacy", selected)
            prepared.save(base / "prepared")
            shutil.copytree(target, base / "relocated")
            loaded = PreparedAnalysis.load(base / "prepared", base / "relocated")
            self.assertEqual(loaded.model.generated_contracts, generated)
            self.assertEqual(loaded.preparation_fingerprint, prepared.preparation_fingerprint)
            with patch(
                "orchestrator.core.contracts.generation.generate_autooas",
                side_effect=AssertionError("Analysis must reuse prepared evidence"),
            ):
                report = await analyze(loaded, Pillar.LOGICAL)
            assert report.analysis is not None
            rest = next(
                r for r in report.analysis.results if r.check_id == "contract.rest_compatibility"
            )
            issues = " ".join(v.issue for v in rest.violations)
            self.assertIn("spring", issues)
            self.assertIn("quarkus", issues)
            self.assertIn("/missing", issues)
            self.assertTrue(any("AutoOAS" in c.detail for c in rest.coverage))
            for damaged in (
                replace(generated[0], generator="wrong"),
                replace(generated[0], profile="other"),
                replace(generated[0], coverage=()),
            ):
                with self.subTest(damaged=damaged.profile), self.assertRaises(ValueError):
                    replace(
                        loaded,
                        model=replace(loaded.model, generated_contracts=(damaged, *generated[1:])),
                    ).verify()
            declared = replace(loaded, contract_source=ContractSource.DECLARED)
            self.assertIn(
                "/legacy", declared.validator_cache().specs[base / "relocated"]["spring"]["paths"]
            )

    async def test_invalid_source_ownership_failure_timeout_and_cancellation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            manifest = subject(root)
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
