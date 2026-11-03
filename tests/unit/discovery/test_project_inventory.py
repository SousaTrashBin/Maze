"""Project ownership is independent of the number of build files."""

import tempfile
import unittest
from pathlib import Path

from orchestrator.core.discovery.inventory import ModuleRole, project_inventory
from orchestrator.core.discovery.services import discover_services


class ProjectInventoryTests(unittest.TestCase):
    def test_maven_application_library_aggregator_and_unknown(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "pom.xml").write_text("<project><packaging>pom</packaging></project>")
            for name in ("api", "shared", "unknown"):
                directory = root / name
                (directory / "src/main/java").mkdir(parents=True)
                dependencies = (
                    "<dependencies><dependency><groupId>example</groupId>"
                    "<artifactId>shared</artifactId></dependency></dependencies>"
                    if name == "api"
                    else ""
                )
                (directory / "pom.xml").write_text(
                    f"<project><groupId>example</groupId><artifactId>{name}</artifactId>"
                    f"{dependencies}</project>"
                )
            (root / "api/src/main/java/Application.java").write_text(
                "import org.springframework.boot.autoconfigure.SpringBootApplication;"
                "@SpringBootApplication class Application {}"
            )
            inventory = project_inventory(root)
            modules = {module.root: module for module in inventory.modules}
            self.assertEqual(modules["."].role, ModuleRole.AGGREGATOR)
            self.assertEqual(modules["api"].role, ModuleRole.APPLICATION)
            self.assertEqual(modules["shared"].role, ModuleRole.LIBRARY)
            self.assertEqual(modules["unknown"].role, ModuleRole.UNKNOWN)
            self.assertEqual(modules["api"].project_dependencies, ("shared",))
            self.assertEqual(modules["api"].framework, "spring")
            self.assertEqual({s.root for s in discover_services(root)}, {"api", "unknown"})

    def test_gradle_kotlin_dsl_is_not_kotlin_application_source(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "build.gradle.kts").write_text(
                'plugins { id("org.springframework.boot") version "3.5.9" }'
            )
            module = project_inventory(root).modules[0]
            self.assertEqual(module.framework, "spring")
            self.assertEqual(module.framework_version, "3.5.9")
            self.assertEqual(module.role, ModuleRole.UNKNOWN)
            self.assertIn("effective", " ".join(module.diagnostics).lower())

    def test_commented_application_annotation_cannot_hide_library(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in ("api", "shared"):
                directory = root / name
                (directory / "src/main/java").mkdir(parents=True)
                (directory / "pom.xml").write_text(
                    f"<project><groupId>example</groupId><artifactId>{name}</artifactId>"
                    + (
                        "<dependencies><dependency><groupId>example</groupId>"
                        "<artifactId>shared</artifactId></dependency></dependencies>"
                        if name == "api"
                        else ""
                    )
                    + "</project>"
                )
            (root / "shared/src/main/java/Model.java").write_text(
                "// @SpringBootApplication\nclass Model {}"
            )
            modules = {m.root: m for m in project_inventory(root).modules}
            self.assertEqual(modules["shared"].role, ModuleRole.LIBRARY)

    def test_gradle_settings_and_project_libraries_do_not_become_extra_services(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "settings.gradle.kts").write_text('include(":api", ":shared")')
            (root / "build.gradle.kts").write_text("plugins { base }")
            for name in ("api", "shared"):
                directory = root / name
                (directory / "src/main/java").mkdir(parents=True)
                (directory / "build.gradle.kts").write_text(
                    'dependencies { implementation(project(":shared")) }'
                    if name == "api"
                    else "plugins { `java-library` }"
                )
            (root / "api/src/main/java/Application.java").write_text(
                "@org.springframework.boot.autoconfigure.SpringBootApplication class Application {}"
            )
            (root / "shared/src/main/java/Value.java").write_text("class Value {}")
            modules = {m.root: m for m in project_inventory(root).modules}
            self.assertEqual(modules["."].role, ModuleRole.AGGREGATOR)
            self.assertEqual(modules["api"].project_dependencies, ("shared",))
            self.assertEqual(modules["shared"].role, ModuleRole.LIBRARY)
            self.assertEqual({s.root for s in discover_services(root)}, {"api"})
            (root / "compose.yaml").write_text("services:\n  shared:\n    build: ./shared\n")
            self.assertEqual({s.root for s in discover_services(root)}, {"api", "shared"})
