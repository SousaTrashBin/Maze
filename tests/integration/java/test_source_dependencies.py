"""Local library sources resolve without compiling or reading target binaries."""

import tempfile
import unittest
from pathlib import Path

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.capture import capture
from orchestrator.core.discovery.inventory import project_inventory
from orchestrator.core.discovery.services import discover_services
from orchestrator.core.java.extraction import extract_java
from orchestrator.core.java.inputs import source_inputs


class SourceDependencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_project_library_is_resolution_input_without_becoming_a_service(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "pom.xml").write_text(
                "<project><modelVersion>4.0.0</modelVersion><groupId>example</groupId>"
                "<artifactId>root</artifactId><version>1</version><packaging>pom</packaging>"
                "<modules><module>app</module><module>library</module></modules></project>"
            )
            for name in ("app", "library"):
                java = root / name / "src/main/java/example"
                java.mkdir(parents=True)
                dependencies = (
                    "<dependencies><dependency><groupId>example</groupId><artifactId>library</artifactId><version>1</version></dependency>"
                    "<dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId><version>3.4.0</version></dependency></dependencies>"
                    if name == "app"
                    else ""
                )
                (root / name / "pom.xml").write_text(
                    "<project><modelVersion>4.0.0</modelVersion><groupId>example</groupId>"
                    f"<artifactId>{name}</artifactId><version>1</version>{dependencies}</project>"
                )
            (root / "app/src/main/java/example/App.java").write_text(
                "package example; @org.springframework.boot.autoconfigure.SpringBootApplication class App {}"
            )
            (root / "app/src/main/java/example/Payload.java").write_text(
                "package example; public class Payload { public Base shared; public String own; }"
            )
            (root / "library/src/main/java/example/Base.java").write_text(
                "package example; public class Base { public Integer inherited; }"
            )
            binary = root / "app/target/classes"
            binary.mkdir(parents=True)
            (binary / "Unknown.class").write_bytes(b"not bytecode; must never be loaded")
            (root / "untrusted.jar").write_bytes(b"not a jar; must never be opened")
            captured = capture(root)
            cache = ExtractionCache(root)
            inventory = project_inventory(root, cache=cache)
            services = discover_services(root, cache=cache)
            self.assertEqual([service.name for service in services], ["app"])
            inputs = source_inputs(
                root, services, inventory=inventory, file_hashes=captured.file_hashes
            )
            self.assertEqual(
                [source.path for source in inputs[0].resolution_sources],
                ["library/src/main/java/example/Base.java"],
            )
            self.assertFalse(
                any(
                    source.path.endswith((".jar", ".class"))
                    for source in (*inputs[0].sources, *inputs[0].resolution_sources)
                )
            )
            facts = await extract_java(root, services, inputs=inputs)
            payload = next(dto for dto in facts.dtos if dto.name == "example.Payload")
            self.assertEqual({field.property_name for field in payload.fields}, {"own", "shared"})
            shared = next(field for field in payload.fields if field.property_name == "shared")
            self.assertEqual(shared.shape.name, "example.Base")
            self.assertTrue(all(not dto.file.startswith("library/") for dto in facts.dtos))

    async def test_diamond_libraries_resolve_for_two_apps_without_foreign_facts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            dependencies = {
                "first": ("left", "right"),
                "second": ("left", "right"),
                "left": ("base",),
                "right": ("base",),
                "base": (),
            }
            for name, libraries in dependencies.items():
                java = root / name / "src/main/java/example"
                java.mkdir(parents=True)
                deps = "".join(
                    f"<dependency><groupId>example</groupId><artifactId>{lib}</artifactId></dependency>"
                    for lib in libraries
                )
                (root / name / "pom.xml").write_text(
                    f"<project><groupId>example</groupId><artifactId>{name}</artifactId>"
                    f"<dependencies>{deps}</dependencies></project>"
                )
                if name in {"first", "second"}:
                    (java / "App.java").write_text(
                        "package example; @org.springframework.boot.autoconfigure.SpringBootApplication class App {}"
                    )
                    (java / "Payload.java").write_text(
                        "package example; public class Payload { public Left left; public Right right; public Base base; }"
                    )
                else:
                    (java / f"{name.title()}.java").write_text(
                        f"package example; public class {name.title()} {{ public int value; }}"
                    )
            captured = capture(root)
            cache = ExtractionCache(root)
            inventory = project_inventory(root, cache=cache)
            services = discover_services(root, cache=cache)
            self.assertEqual([s.name for s in services], ["first", "second"])
            inputs = source_inputs(
                root, services, inventory=inventory, file_hashes=captured.file_hashes
            )
            for item in inputs:
                self.assertEqual(len(item.resolution_sources), 3)
                self.assertEqual(len({s.path for s in item.resolution_sources}), 3)
            facts = await extract_java(root, services, inputs=inputs)
            for service in services:
                payload = next(
                    d
                    for d in facts.dtos
                    if d.service == service.name and d.name == "example.Payload"
                )
                self.assertEqual(
                    {f.shape.name for f in payload.fields},
                    {"example.Left", "example.Right", "example.Base"},
                )
            self.assertTrue(all(d.file.startswith(d.service + "/") for d in facts.dtos))
            self.assertFalse(
                any(d.file.split("/")[0] in {"left", "right", "base"} for d in facts.dtos)
            )

    async def test_no_owned_java_skips_worker_but_preserves_mixed_service_facts(self):
        from unittest.mock import patch

        from orchestrator.core.discovery.services import Service
        from orchestrator.core.java.models import JavaFacts
        from orchestrator.core.tooling.toolchain import run_tool_batch

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "scripts").mkdir()
            (root / "scripts/main.py").write_text("print('unsupported provider')")
            scripts = Service("scripts", "scripts")
            with patch(
                "orchestrator.core.java.extraction.run_tool_batch",
                side_effect=AssertionError("No Java work exists"),
            ):
                facts = await extract_java(root, (scripts,))
            self.assertEqual(facts, JavaFacts())
            java = root / "app/src/main/java"
            java.mkdir(parents=True)
            (java / "Item.java").write_text("public class Item { public String name; }")
            app = Service("app", "app")
            expected = await extract_java(root, (app,))
            with patch(
                "orchestrator.core.java.extraction.run_tool_batch", wraps=run_tool_batch
            ) as batch:
                actual = await extract_java(root, (scripts, app))
            self.assertEqual(actual, expected)
            self.assertEqual(len(batch.call_args.args[1]), 1)
