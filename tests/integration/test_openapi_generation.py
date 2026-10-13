"""Real SmallRye and JavaParser evidence without starting fixture applications."""

import hashlib
import json
import os
import shutil
import subprocess
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.contracts.generation import ContractSource, generate_contracts
from orchestrator.core.discovery.services import discover_services
from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.toolchain import TOOLS, tool_command
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.models import Pillar
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support import microservices, tool_environment


def compile_provider(target: Path, framework: str) -> Path:
    java = Path(tool_command("smallrye")[0])
    if framework == "spring":
        jar = "spring-web-6.2.11.jar"
        annotations = (
            "import org.springframework.web.bind.annotation.*; "
            '@RestController @RequestMapping("/actual")'
        )
        method = '@GetMapping(produces="application/json")'
    else:
        jar = "jakarta.ws.rs-api-3.1.0.jar"
        annotations = 'import jakarta.ws.rs.*; @Path("/actual")'
        method = '@GET @Produces("application/json")'
    source = target / "payments/src/main/java/Provider.java"
    # Loading this class would fail; indexing it must still produce a schema.
    source.write_text(
        annotations + " public class Provider { "
        'static { if (System.nanoTime() != 0) throw new AssertionError("target initialized"); } '
        + method
        + ' public Integer price() { throw new AssertionError("target invoked"); } }'
    )
    classes = target / "payments/target/classes"
    command = [
        str(java.with_name("javac")),
        "--release",
        "17",
        "-proc:none",
        "-cp",
        str(TOOLS / "lib" / jar),
        "-d",
        str(classes),
        str(source),
    ]
    subprocess.run(command, check=True, capture_output=True, text=True, timeout=30)
    manifest = target / "maze-generation.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "services": {
                    "payments": {
                        "framework": framework,
                        "classes": ["payments/target/classes"],
                        "dependencies": [],
                        "context_path": "/",
                        "preparation": "javac --release 17 -proc:none Provider.java (isolated test fixture)",
                    }
                },
            }
        )
    )
    return manifest


class OpenApiGenerationTests(unittest.IsolatedAsyncioTestCase):
    async def test_dependency_endpoints_do_not_become_owned_routes_and_duplicates_fail(self):
        with microservices() as target:
            manifest = compile_provider(target, "quarkus")
            java = Path(tool_command("smallrye")[0])
            library = target / "library"
            library.mkdir()
            source = library / "Other.java"
            source.write_text(
                'import jakarta.ws.rs.*; @Path("/foreign") public class Other { @GET public Integer get() { throw new AssertionError(); } }'
            )
            subprocess.run(
                [
                    str(java.with_name("javac")),
                    "--release",
                    "17",
                    "-proc:none",
                    "-cp",
                    str(TOOLS / "lib/jakarta.ws.rs-api-3.1.0.jar"),
                    "-d",
                    str(library / "classes"),
                    str(source),
                ],
                check=True,
                capture_output=True,
                timeout=30,
            )
            jar = library / "types.jar"
            subprocess.run(
                [
                    str(java.with_name("jar")),
                    "--create",
                    "--file",
                    str(jar),
                    "-C",
                    str(library / "classes"),
                    ".",
                ],
                check=True,
                capture_output=True,
                timeout=30,
            )
            data = json.loads(manifest.read_text())
            shutil.copy(TOOLS / "lib/jakarta.ws.rs-api-3.1.0.jar", library / "api.jar")
            data["services"]["payments"]["dependencies"] = ["library/types.jar", "library/api.jar"]
            manifest.write_text(json.dumps(data))
            generated = await generate_contracts(target, discover_services(target), manifest)
            self.assertEqual(set(generated[0].decode()["paths"]), {"/actual"})
            subprocess.run(
                [
                    str(java.with_name("jar")),
                    "--create",
                    "--file",
                    str(jar),
                    "-C",
                    str(target / "payments/target/classes"),
                    ".",
                ],
                check=True,
                capture_output=True,
                timeout=30,
            )
            with self.assertRaises(ScanError):
                await generate_contracts(target, discover_services(target), manifest)

    async def test_both_frameworks_generate_and_drive_real_consumer_checks(self):
        for framework in ("spring", "quarkus"):
            with (
                self.subTest(framework=framework),
                microservices() as target,
                patch.dict(os.environ, tool_environment()),
            ):
                manifest = compile_provider(target, framework)
                (target / "payments/openapi.json").write_text(
                    json.dumps(
                        {
                            "openapi": "3.0.3",
                            "info": {"title": "Declared", "version": "1"},
                            "paths": {
                                "/stale": {"get": {"responses": {"200": {"description": "OK"}}}}
                            },
                        }
                    )
                )
                consumer = target / "orders/src/main/java/PaymentsClient.java"
                consumer.write_text(
                    '@org.springframework.cloud.openfeign.FeignClient(name="payments") interface PaymentsClient { @GetMapping("/actual") Integer price(); }'
                )
                declared = await prepare(target, generation_manifest=manifest)
                generated = declared.model.generated_contracts[0]
                operation = generated.decode()["paths"]["/actual"]["get"]
                self.assertEqual(
                    operation["responses"]["200"]["content"]["application/json"]["schema"]["type"],
                    "integer",
                )
                self.assertTrue(declared.model.contracts)
                self.assertTrue(declared.model.contract_coverage)
                report = await analyze(declared, Pillar.LOGICAL)
                rest = next(
                    r
                    for r in report.analysis.results
                    if r.check_id == "contract.rest_compatibility"
                )
                self.assertTrue(any("/actual" in v.issue for v in rest.violations))
                selected = await prepare(
                    target, generation_manifest=manifest, contract_source=ContractSource.GENERATED
                )
                report = await analyze(selected, Pillar.LOGICAL)
                rest = next(
                    r
                    for r in report.analysis.results
                    if r.check_id == "contract.rest_compatibility"
                )
                self.assertFalse(rest.violations)
                self.assertTrue(
                    any("annotation schema is bounded" in c.detail for c in rest.coverage)
                )
                consumer.write_text(
                    consumer.read_text().replace("Integer price()", "Boolean price()")
                )
                incompatible = await prepare(
                    target, generation_manifest=manifest, contract_source=ContractSource.GENERATED
                )
                report = await analyze(incompatible, Pillar.LOGICAL)
                rest = next(
                    r
                    for r in report.analysis.results
                    if r.check_id == "contract.rest_compatibility"
                )
                self.assertTrue(rest.violations)

    async def test_generated_fallback_and_bundle_roundtrip_keep_provenance_and_limits(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            manifest = compile_provider(target, "quarkus")
            for path in (target / "payments").rglob("openapi.*"):
                path.unlink()
            (target / "orders/src/main/java/PaymentsClient.java").write_text(
                '@org.springframework.cloud.openfeign.FeignClient(name="payments") interface PaymentsClient { @GetMapping("/removed") Integer price(); }'
            )
            prepared = await prepare(
                target,
                generation_manifest=manifest,
                changes=("payments/src/main/java/Provider.java",),
            )
            bundle = target.parent / "prepared"
            prepared.save(bundle)
            inventory = json.loads((bundle / "manifest.json").read_text())
            self.assertEqual(
                set(inventory["modules"]),
                {
                    "services",
                    "http",
                    "topology",
                    "architecture",
                    "contracts",
                    "protobuf",
                    "maven",
                    "java",
                    "scans",
                },
            )
            openapi_path = bundle / inventory["openapi"]["payments"]["path"]
            self.assertIn("/actual", json.loads(openapi_path.read_text())["paths"])
            relocated = target.parent / "relocated"
            shutil.copytree(target, relocated)
            with patch(
                "orchestrator.core.contracts.generation.run_tool",
                side_effect=AssertionError("regenerated"),
            ):
                restored = PreparedAnalysis.load(bundle, relocated)
                self.assertEqual(restored.model, prepared.model)
                self.assertEqual(restored.preparation_fingerprint, prepared.preparation_fingerprint)
                self.assertEqual(restored.affected, prepared.affected)
                report = await analyze(restored, Pillar.LOGICAL)
            rest = next(
                r for r in report.analysis.results if r.check_id == "contract.rest_compatibility"
            )
            self.assertTrue(any("/removed" in v.issue for v in rest.violations))
            self.assertTrue(any("annotation schema is bounded" in c.detail for c in rest.coverage))
            with self.assertRaisesRegex(ValueError, "already exists"):
                prepared.save(bundle)
            original = (bundle / "http.json").read_bytes()
            (bundle / "http.json").write_bytes(original + b" ")
            with self.assertRaisesRegex(ValueError, "checksum changed"):
                PreparedAnalysis.load(bundle, relocated)
            (bundle / "http.json").write_bytes(original)
            original_openapi = openapi_path.read_bytes()
            openapi_path.write_text("{}")
            with self.assertRaisesRegex(ValueError, "disagrees"):
                PreparedAnalysis.load(bundle, relocated)
            openapi_path.write_bytes(original_openapi)
            metadata = json.loads((bundle / "contracts.json").read_text())
            metadata["generated_contracts"][0]["framework"] = "spring"
            content = json.dumps(metadata).encode()
            (bundle / "contracts.json").write_bytes(content)
            inventory["modules"]["contracts"]["sha256"] = hashlib.sha256(content).hexdigest()
            (bundle / "manifest.json").write_text(json.dumps(inventory))
            with self.assertRaisesRegex(ValueError, "provenance disagrees"):
                PreparedAnalysis.load(bundle, relocated)

    async def test_empty_and_corrupt_bytecode_fail_closed(self):
        with microservices() as target:
            manifest = compile_provider(target, "spring")
            services = discover_services(target)
            class_file = target / "payments/target/classes/Provider.class"
            # A directory containing only module metadata must not open scanning
            # to provider classes from dependency jars.
            provider_bytes = class_file.read_bytes()
            with zipfile.ZipFile(TOOLS / "lib/jakarta.ws.rs-api-3.1.0.jar") as jar:
                module_bytes = jar.read("module-info.class")
            class_file.unlink()
            (class_file.parent / "module-info.class").write_bytes(module_bytes)
            with self.assertRaises(ScanError):
                await generate_contracts(target, services, manifest)
            (class_file.parent / "module-info.class").unlink()
            class_file.write_bytes(provider_bytes)
            class_file.write_bytes(b"not a class file")
            with self.assertRaises(ScanError):
                await generate_contracts(target, services, manifest)
            class_file.unlink()
            with self.assertRaisesRegex(ValueError, "empty"):
                await generate_contracts(target, services, manifest)
