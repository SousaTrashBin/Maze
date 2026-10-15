"""Real JavaParser tests with compiled, deterministic, isolated dependency libraries."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.analysis.cache import ExtractionCache, extraction_scope
from orchestrator.core.communication.http import extract_rest, rest_facts, with_java_facts
from orchestrator.core.communication.topology import extract_topology
from orchestrator.core.coverage import CoverageReason
from orchestrator.core.discovery.services import discover_services
from orchestrator.core.java.extraction import extract_java
from orchestrator.core.java.inputs import JavaResolutionState
from orchestrator.core.java.models import HttpReceiverKind
from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.toolchain import ROOT, java_runtime_version, tool_command
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.java_dependencies import (
    select_java_inputs,
    verify_java_inputs,
)
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support.applications import microservices
from tests.support.environment import tool_environment


def compile_jar(work, name, sources, dependencies=(), *, release=17):
    """Compile fixture bytecode only; no class initialization, annotation processors or tests."""
    directory = work / name
    directory.mkdir()
    classes = directory / "classes"
    classes.mkdir()
    files = []
    for relative, source in sources.items():
        path = directory / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
        files.append(str(path))
    java = Path(tool_command("javaparser")[0])
    subprocess.run(
        [
            str(java.with_name("javac")),
            "--release",
            str(release),
            "-proc:none",
            "-d",
            str(classes),
            "-classpath",
            os.pathsep.join(map(str, dependencies)) or str(classes),
            *files,
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    artifact = work / (name + ".jar")
    with zipfile.ZipFile(artifact, "w") as jar:
        for path in sorted(classes.rglob("*.class")):
            # Fixed zip timestamps make the fixture independent of wall-clock time.
            jar.writestr(zipfile.ZipInfo(path.relative_to(classes).as_posix()), path.read_bytes())
    return artifact


class JavaDependencyTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="maze-java-libraries-")
        work = Path(cls.temporary.name)
        cls.framework = compile_jar(
            work,
            "framework",
            {
                "org/springframework/web/client/RestOperations.java": """
                package org.springframework.web.client;
                public interface RestOperations { <T> T getForObject(String url, Class<T> type); }
            """,
                "org/springframework/web/client/RestTemplate.java": """
                package org.springframework.web.client;
                public class RestTemplate implements RestOperations {
                    public <T> T getForObject(String url, Class<T> type) { return null; }
                }
            """,
            },
        )
        cls.parents = compile_jar(
            work,
            "parents",
            {
                "missing/Tag.java": """package missing;
                public interface Tag extends org.springframework.web.client.RestOperations {}""",
                "missing/Base.java": """package missing;
                public class Base extends org.springframework.web.client.RestTemplate {}""",
            },
            [cls.framework],
        )
        cls.supported = compile_jar(
            work,
            "supported",
            {
                "external/Parent.java": """package external;
                public class Parent extends org.springframework.web.client.RestTemplate {}""",
                "external/Client.java": "package external; public class Client extends Parent {}",
                "external/InterfaceClient.java": """package external;
                public abstract class InterfaceClient implements missing.Tag {}""",
                "external/Incomplete.java": "package external; public class Incomplete extends missing.Base {}",
                "external/Token.java": "package external; public class Token { public String value; }",
                "external/ApiParent.java": "package external; public interface ApiParent { Token fetch(); }",
                "external/PartlySupported.java": "package external; public abstract class PartlySupported extends org.springframework.web.client.RestTemplate implements missing.Tag {}",
            },
            [cls.framework, cls.parents],
        )
        cls.spring_web = ROOT / ".tools/lib/spring-web-6.2.11.jar"
        cls.actual_spring = compile_jar(
            work,
            "actual-spring",
            {
                "external/Actual.java": "package external; public interface Actual extends org.springframework.web.client.RestOperations {}"
            },
            [cls.spring_web],
        )
        cls.other = compile_jar(
            work,
            "other",
            {
                "external/Client.java": """package external; public class Client {
                public <T> T getForObject(String url, Class<T> type) { return null; }
            }""",
                "external/Token.java": "package external; public class Token { public Integer value; }",
            },
        )

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def manifest(self, target, selections, *, state="supplied", release=17):
        directory = target / "dependency-inputs"
        directory.mkdir(exist_ok=True)
        configs = {}
        for service, artifacts in selections.items():
            rows = []
            for artifact in artifacts:
                path = directory / artifact.name
                shutil.copyfile(artifact, path)
                rows.append(
                    {
                        "path": path.relative_to(target).as_posix(),
                        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                        "coordinate": "fixture:" + artifact.stem + ":1",
                    }
                )
            configs[service] = {
                "dependencies": rows,
                "resolution": {
                    "state": state,
                    "scope": "compile",
                    "profiles": [],
                    "tool": "javac",
                    "tool_version": java_runtime_version(),
                    "plugin": "none",
                    "plugin_version": "none",
                    "preparation": f"javac --release {release} -proc:none",
                    "detail": "Isolated fixture inputs; omitted parent JARs remain unresolved",
                    "build_inputs": [service + "/pom.xml"],
                },
            }
        manifest = target / "maze-java-dependencies.json"
        manifest.write_text(json.dumps({"schema_version": 1, "services": configs}))
        return manifest

    def clean_sources(self, target):
        for source in target.rglob("*.java"):
            source.unlink()

    def source(self, target, service="orders", receiver="Client", response="Token"):
        path = target / service / "src/main/java/DependencyCalls.java"
        path.write_text(f"""import external.{receiver}; import external.Token;
            class DependencyCalls {{
                {receiver} rest;
                void call() {{ String label = "😀"; rest.getForObject("http://payments/removed", {response}.class); }}
            }}""")
        return path

    async def test_external_type_and_receiver_become_resolvable_with_jars(self):
        with microservices() as target:
            self.clean_sources(target)
            path = self.source(target)
            services = discover_services(target)
            source_only = await extract_java(target, services)
            self.assertEqual(source_only.http_calls[0].receiver, HttpReceiverKind.UNKNOWN)
            manifest = self.manifest(target, {"orders": [self.supported, self.framework]})
            inputs = select_java_inputs(target, services, manifest)
            facts = await extract_java(target, services, inputs)
            self.assertEqual(facts.http_calls[0].receiver, HttpReceiverKind.SUPPORTED)
            self.assertEqual(facts.responses[0].type, "external.Token")
            line = path.read_text().splitlines()[3]
            column = len(line[: line.index("getForObject")].encode("utf-16-le")) // 2 + 1
            self.assertEqual((facts.http_calls[0].line, facts.http_calls[0].column), (4, column))
            self.assertEqual(facts.responses[0].column, column)
            rest = with_java_facts(extract_rest(target, services, facts), facts)
            self.assertEqual(rest.operations[0].response_type, "external.Token")
            self.assertEqual(rest.operations[0].destination, "payments")
            self.assertEqual(rest.operations[0].column, column)
            graph = await extract_topology(target, services, rest, facts)
            self.assertIn(("orders", "payments"), graph.edges)
            self.assertEqual(graph.graph["calls"][0].file.as_posix(), facts.http_calls[0].file)
            # Compiled library declarations never become source-owned DTO facts.
            self.assertFalse(any(dto.name == "external.Token" for dto in facts.dtos))

    async def test_java21_dependency_bytecode_resolves_without_target_loading(self):
        with microservices() as target, tempfile.TemporaryDirectory() as directory:
            self.clean_sources(target)
            library = compile_jar(
                Path(directory),
                "java21",
                {
                    "external/Client.java": """package external;
                    public class Client extends org.springframework.web.client.RestTemplate {
                        static { if (Boolean.parseBoolean("true")) throw new AssertionError("Target initialized"); }
                        public String label(Object input) {
                            return switch (input) {
                                case Token(String value) when !value.isEmpty() -> value;
                                default -> "";
                            };
                        }
                    }""",
                    "external/Token.java": "package external; public record Token(String value) {}",
                },
                [self.framework],
                release=21,
            )
            with zipfile.ZipFile(library) as jar:
                self.assertEqual(int.from_bytes(jar.read("external/Client.class")[6:8]), 65)
            self.source(target)
            services = discover_services(target)
            manifest = self.manifest(target, {"orders": [library]}, release=21)
            partial = await extract_java(
                target, services, select_java_inputs(target, services, manifest)
            )
            self.assertEqual(partial.http_calls[0].receiver, HttpReceiverKind.UNKNOWN)
            manifest = self.manifest(target, {"orders": [library, self.framework]}, release=21)
            facts = await extract_java(
                target, services, select_java_inputs(target, services, manifest)
            )
            self.assertEqual(facts.http_calls[0].receiver, HttpReceiverKind.SUPPORTED)
            self.assertEqual(facts.responses[0].type, "external.Token")
            self.assertFalse(any(dto.name == "external.Token" for dto in facts.dtos))

    async def test_pinned_spring_artifact_and_public_preparation_cli(self):
        with microservices() as target, tempfile.TemporaryDirectory() as temporary:
            self.clean_sources(target)
            self.source(target, receiver="Actual", response="Integer")
            services = discover_services(target)
            manifest = self.manifest(target, {"orders": [self.actual_spring]})
            unresolved = await extract_java(
                target, services, select_java_inputs(target, services, manifest)
            )
            self.assertEqual(unresolved.http_calls[0].receiver, HttpReceiverKind.UNKNOWN)
            manifest = self.manifest(target, {"orders": [self.actual_spring, self.spring_web]})
            resolved = await extract_java(
                target, services, select_java_inputs(target, services, manifest)
            )
            self.assertEqual(resolved.http_calls[0].receiver, HttpReceiverKind.SUPPORTED)
            output = Path(temporary) / "prepared"
            command = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "orchestrator.pipeline",
                    "prepare",
                    "--target",
                    str(target),
                    "--java-dependencies",
                    str(manifest),
                    "--output",
                    str(output),
                ],
                cwd=ROOT,
                env=tool_environment(),
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(command.returncode, 0, command.stderr)
            loaded = PreparedAnalysis.load(output, target)
            self.assertEqual(loaded.model.rest.operations[0].destination, "payments")
            self.assertEqual(len(loaded.model.java_inputs[1].dependencies), 2)
            # Coordinate labels/recorded versions accompany authoritative content identities.
            manifest_data = json.loads(manifest.read_text())
            manifest_data["services"]["orders"]["dependencies"][1]["coordinate"] = (
                "org.springframework:spring-web:6.2.11"
            )
            manifest.write_text(json.dumps(manifest_data))
            with self.assertRaises(ValueError):
                PreparedAnalysis.load(output, target)

    async def test_partial_class_and_interface_ancestry_remains_unknown(self):
        with microservices() as target:
            self.clean_sources(target)
            path = self.source(target, receiver="InterfaceClient", response="Integer")
            services = discover_services(target)
            manifest = self.manifest(target, {"orders": [self.supported, self.framework]})
            facts = await extract_java(
                target, services, select_java_inputs(target, services, manifest)
            )
            self.assertEqual(facts.http_calls[0].receiver, HttpReceiverKind.UNKNOWN)
            rest = with_java_facts(extract_rest(target, services, facts), facts)
            self.assertTrue(any("receiver" in c.detail for c in rest.coverage))
            path.write_text(path.read_text().replace("InterfaceClient", "Incomplete"))
            facts = await extract_java(
                target, services, select_java_inputs(target, services, manifest)
            )
            self.assertEqual(facts.http_calls[0].receiver, HttpReceiverKind.UNKNOWN)
            manifest = self.manifest(
                target, {"orders": [self.supported, self.framework, self.parents]}
            )
            facts = await extract_java(
                target, services, select_java_inputs(target, services, manifest)
            )
            self.assertEqual(facts.http_calls[0].receiver, HttpReceiverKind.SUPPORTED)
            # An affirmative Spring branch remains provable despite a missing unrelated parent.
            path.write_text(path.read_text().replace("Incomplete", "InterfaceClient"))
            facts = await extract_java(
                target, services, select_java_inputs(target, services, manifest)
            )
            self.assertEqual(facts.http_calls[0].receiver, HttpReceiverKind.SUPPORTED)

    async def test_source_shadowing_ownership_and_inherited_operation_gaps(self):
        with microservices() as target:
            self.clean_sources(target)
            self.source(target, response="Integer")
            source_root = target / "orders/src/main/java"
            local = source_root / "external/Client.java"
            local.parent.mkdir()
            local.write_text(
                "package external; public class Client { public <T> T getForObject(String url, Class<T> type) { return null; } }"
            )
            inherited = source_root / "Inherited.java"
            inherited.write_text(
                '@org.springframework.cloud.openfeign.FeignClient(url="http://payments") interface Inherited extends external.ApiParent {}'
            )
            nested = source_root / "nested"
            nested.mkdir()
            (nested / "pom.xml").write_text(
                "<project><modelVersion>4.0.0</modelVersion><groupId>fixture</groupId><artifactId>nested</artifactId></project>"
            )
            (nested / "Client.java").write_text(
                "package nested; public class Client extends org.springframework.web.client.RestTemplate {}"
            )
            (source_root / "NestedUse.java").write_text(
                'class NestedUse { nested.Client rest; void call() { rest.getForObject("http://payments/removed", Integer.class); } }'
            )
            services = discover_services(target)
            manifest = self.manifest(target, {"orders": [self.supported, self.framework]})
            facts = await extract_java(
                target, services, select_java_inputs(target, services, manifest)
            )
            receivers = {c.file: c.receiver for c in facts.http_calls}
            self.assertEqual(
                receivers["orders/src/main/java/DependencyCalls.java"], HttpReceiverKind.OTHER
            )
            self.assertEqual(
                receivers["orders/src/main/java/NestedUse.java"], HttpReceiverKind.UNKNOWN
            )
            self.assertTrue(any("Inherited client methods" in c.detail for c in facts.coverage))
            self.assertFalse(facts.client_methods)
            # Even a partially known hierarchy can affirm a separate known Spring branch.
            local.unlink()
            self.source(target, receiver="PartlySupported", response="Integer")
            facts = await extract_java(
                target, services, select_java_inputs(target, services, manifest)
            )
            self.assertEqual(facts.http_calls[0].receiver, HttpReceiverKind.SUPPORTED)

    async def test_conflicting_versions_are_isolated_and_unrelated_receiver_is_excluded(self):
        with microservices() as target:
            self.clean_sources(target)
            self.source(target)
            self.source(target, "payments")
            services = discover_services(target)
            manifest = self.manifest(
                target,
                {
                    "orders": [self.supported, self.framework],
                    "payments": [self.other],
                },
            )
            inputs = select_java_inputs(target, services, manifest)
            facts = await extract_java(target, services, inputs)
            self.assertEqual(
                [c.receiver for c in facts.http_calls],
                [
                    HttpReceiverKind.SUPPORTED,
                    HttpReceiverKind.OTHER,
                ],
            )
            rest = with_java_facts(extract_rest(target, services, facts), facts)
            self.assertEqual([op.source for op in rest.operations], ["orders"])
            self.assertFalse(any(c.file.startswith("payments/") for c in rest.coverage))
            # Neither analyzer runtime classpath nor unrelated service solver gets target jars.
            self.assertFalse(
                any("dependency-inputs" in entry for entry in tool_command("javaparser"))
            )

    async def test_input_context_invalidates_java_rest_and_graph_caches(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            self.clean_sources(target)
            self.source(target, response="Integer")
            services = discover_services(target)
            manifest = self.manifest(target, {"orders": [self.supported, self.framework]})
            cache = ExtractionCache(target)
            with extraction_scope(cache):
                first = select_java_inputs(target, services, manifest)
                facts = await extract_java(target, services, first)
                self.assertIs(facts, await extract_java(target, services, first))
                cache.rest = with_java_facts(extract_rest(target, services, facts), facts)
                cache.graph = await extract_topology(target, services, cache.rest, facts)
                changed = replace(
                    first[1], resolution=replace(first[1].resolution, profiles=("prod",))
                )
                second = await extract_java(target, services, (first[0], changed, *first[2:]))
                self.assertIsNot(facts, second)
                self.assertIsNone(cache.rest)
                self.assertIsNone(cache.graph)
                manifest = self.manifest(target, {"orders": [self.other]})
                other = select_java_inputs(target, services, manifest)
                third = await extract_java(target, services, other)
                self.assertEqual(third.http_calls[0].receiver, HttpReceiverKind.OTHER)
                self.assertFalse((await rest_facts(target)).operations)
                (target / other[1].dependencies[0].path).write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "dependency changed"):
                    await rest_facts(target)

    async def test_prepared_round_trip_relocation_and_configuration_identity(self):
        with (
            microservices() as target,
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(os.environ, tool_environment()),
        ):
            self.clean_sources(target)
            self.source(target, response="Integer")
            manifest = self.manifest(target, {"orders": [self.supported, self.framework]})
            prepared = await prepare(
                target, changes=("payments/pom.xml",), java_dependency_manifest=manifest
            )
            self.assertEqual(prepared.affected, ("orders", "payments"))
            bundle = Path(temporary) / "prepared"
            prepared.save(bundle)
            relocated = Path(temporary) / "relocated"
            shutil.copytree(target, relocated)
            shutil.rmtree(target)
            loaded = PreparedAnalysis.load(bundle, relocated)
            self.assertEqual(loaded.model.java_inputs, prepared.model.java_inputs)
            self.assertEqual(loaded.model.rest, prepared.model.rest)
            self.assertEqual(loaded.model.calls, prepared.model.calls)
            self.assertEqual(loaded.preparation_fingerprint, prepared.preparation_fingerprint)
            self.assertNotIn(str(ROOT), json.dumps(loaded.to_dict()["java_inputs"]))
            forged = replace(
                loaded.model.java_inputs[1],
                resolution=replace(loaded.model.java_inputs[1].resolution, profiles=("prod",)),
            )
            changed = replace(
                loaded,
                model=replace(
                    loaded.model,
                    java_inputs=(
                        loaded.model.java_inputs[0],
                        forged,
                        *loaded.model.java_inputs[2:],
                    ),
                ),
            )
            self.assertNotEqual(changed.preparation_fingerprint, loaded.preparation_fingerprint)
            with self.assertRaisesRegex(ValueError, "disagree"):
                changed.verify()
            dependency = relocated / loaded.model.java_inputs[1].dependencies[0].path
            dependency.unlink()
            with self.assertRaises(ValueError):
                PreparedAnalysis.load(bundle, relocated)

    async def test_partial_preparation_retains_coverage_and_conservative_selection(self):
        with (
            microservices() as target,
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(os.environ, tool_environment()),
        ):
            self.clean_sources(target)
            self.source(target, response="Integer")
            manifest = self.manifest(
                target, {"orders": [self.supported, self.framework]}, state="partial"
            )
            prepared = await prepare(
                target, changes=("payments/pom.xml",), java_dependency_manifest=manifest
            )
            self.assertEqual(
                prepared.model.java_inputs[1].resolution.state, JavaResolutionState.PARTIAL
            )
            self.assertEqual(prepared.affected, ("inventory", "orders", "payments"))
            gaps = [c for c in prepared.model.coverage if "preparation is partial" in c.detail]
            self.assertTrue(gaps)
            self.assertEqual(gaps[0].reason, CoverageReason.UNSUPPORTED_SOURCE)
            bundle = Path(temporary) / "prepared.json"
            prepared.save(bundle)
            self.assertEqual(
                PreparedAnalysis.load(bundle, target).model.coverage, prepared.model.coverage
            )
            broken = replace(prepared, model=replace(prepared.model, coverage=()))
            with self.assertRaisesRegex(ValueError, "coverage is incomplete"):
                broken.verify()

    async def test_malformed_selections_and_failed_replacement_cannot_reuse_cached_facts(self):
        with microservices() as target:
            self.clean_sources(target)
            self.source(target)
            services = discover_services(target)
            manifest = self.manifest(target, {"orders": [self.supported, self.framework]})
            original = manifest.read_text()
            mutations = [
                {"schema_version": 1, "services": {"orders": None}},
                {"schema_version": True, "services": {"orders": {}}},
            ]
            for field, value in (
                ("state", []),
                ("scope", []),
                ("profiles", ["prod", "prod"]),
                ("tool", ""),
            ):
                data = json.loads(original)
                data["services"]["orders"]["resolution"][field] = value
                mutations.append(data)
            for mutation in mutations:
                manifest.write_text(json.dumps(mutation))
                with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                    select_java_inputs(target, services, manifest)
            manifest.write_text('{"schema_version":1,"services":{"orders":null,"orders":{}}}')
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                select_java_inputs(target, services, manifest)
            manifest.write_text(original)
            first = select_java_inputs(target, services, manifest)
            forged_runtime = replace(first[1], java_runtime="changed-JDK")
            with self.assertRaisesRegex(ValueError, "source/analyzer"):
                verify_java_inputs(target, (first[0], forged_runtime, *first[2:]), services)
            cache = ExtractionCache(target)
            with extraction_scope(cache):
                facts = await extract_java(target, services, first)
                self.assertEqual(facts.http_calls[0].receiver, HttpReceiverKind.SUPPORTED)
                artifact = target / "broken.jar"
                with zipfile.ZipFile(artifact, "w") as jar:
                    jar.writestr("Broken.class", b"\xca\xfe\xba\xbe")
                manifest = self.manifest(target, {"orders": [artifact]})
                broken = select_java_inputs(target, services, manifest)
                with self.assertRaises(ScanError):
                    await extract_java(target, services, broken)
                self.assertIsNone(cache.java)
                self.assertIsNone(cache.rest)
                self.assertIsNone(cache.graph)
                with self.assertRaises(ScanError):
                    await extract_java(target, services)

    async def test_invalid_ambiguous_and_changed_artifacts_fail_closed(self):
        with microservices() as target:
            self.clean_sources(target)
            self.source(target)
            services = discover_services(target)
            manifest = self.manifest(target, {"orders": [self.supported, self.framework]})
            inputs = select_java_inputs(target, services, manifest)
            for mutation in (
                "missing",
                "checksum",
                "duplicate",
                "class_collision",
                "path",
                "multirelease",
                "malformed",
                "embedded",
            ):
                data = json.loads(manifest.read_text())
                row = data["services"]["orders"]["dependencies"][0]
                artifact = target / row["path"]
                original = artifact.read_bytes()
                if mutation == "missing":
                    artifact.unlink()
                elif mutation == "checksum":
                    row["sha256"] = "0" * 64
                elif mutation == "duplicate":
                    data["services"]["orders"]["dependencies"].append(dict(row))
                elif mutation == "class_collision":
                    shutil.copyfile(artifact, target / "collision.jar")
                    data["services"]["orders"]["dependencies"].append(
                        {**row, "path": "collision.jar"}
                    )
                elif mutation == "path":
                    row["path"] = str(artifact)
                else:
                    with zipfile.ZipFile(artifact, "w") as jar:
                        name = {
                            "multirelease": "META-INF/versions/17/Thing.class",
                            "embedded": "BOOT-INF/classes/Thing.class",
                            "malformed": "Thing.class",
                        }[mutation]
                        jar.writestr(name, b"bad-class")
                    row["sha256"] = hashlib.sha256(artifact.read_bytes()).hexdigest()
                manifest.write_text(json.dumps(data))
                with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                    select_java_inputs(target, services, manifest)
                artifact.write_bytes(original)
                manifest = self.manifest(target, {"orders": [self.supported, self.framework]})
            config = json.loads(manifest.read_text())
            config["services"]["orders"]["resolution"]["profiles"] = ["prod"]
            manifest.write_text(json.dumps(config))
            with self.assertRaisesRegex(ValueError, "resolution inputs changed"):
                verify_java_inputs(target, inputs, services)
            # Structurally broken bytecode is an analyzer failure, not a clean parse.
            artifact = target / "broken.jar"
            with zipfile.ZipFile(artifact, "w") as jar:
                jar.writestr("Broken.class", b"\xca\xfe\xba\xbe")
            manifest = self.manifest(target, {"orders": [artifact]})
            with self.assertRaises(ScanError):
                await extract_java(target, services, select_java_inputs(target, services, manifest))
