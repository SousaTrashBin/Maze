"""Local library sources resolve without compiling or reading target binaries."""

import tempfile
import unittest
from pathlib import Path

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
            services = discover_services(root)
            self.assertEqual([service.name for service in services], ["app"])
            inputs = source_inputs(root, services)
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
            facts = await extract_java(root, services)
            payload = next(dto for dto in facts.dtos if dto.name == "example.Payload")
            self.assertEqual({field.property_name for field in payload.fields}, {"own", "shared"})
            shared = next(field for field in payload.fields if field.property_name == "shared")
            self.assertEqual(shared.shape.name, "example.Base")
            self.assertTrue(all(not dto.file.startswith("library/") for dto in facts.dtos))
