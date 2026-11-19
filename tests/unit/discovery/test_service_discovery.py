"""Ownership and configuration boundaries without target execution."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.discovery.compose import read_compose
from orchestrator.core.discovery.config import read_config
from orchestrator.core.discovery.services import Service, discover_services, owner, service_aliases


class ServiceDiscoveryTests(unittest.TestCase):
    def test_owner_uses_deepest_root_without_prefix_or_inventory_leakage(self):
        services = (
            Service("fallback", "."),
            Service("parent", "api"),
            Service("child", "api/./nested/"),
            Service("same-root-later", "api/nested"),
        )
        for path, expected in (
            ("api", "parent"),
            ("api/Main.java", "parent"),
            ("api/nested/Main.java", "child"),
            ("api/nested", "child"),
            ("api-other/Main.java", "fallback"),
            ("unowned/Main.java", "fallback"),
            (".", "fallback"),
        ):
            with self.subTest(path=path):
                self.assertEqual(owner(path, services), expected)
        self.assertIsNone(owner("api-other/Main.java", services[1:]))
        self.assertIsNone(owner("api/Main.java", ()))
        self.assertEqual(owner("api/Main.java", (Service("baseline", "api"),)), "baseline")

    def test_compose_roots_python_apps_and_runtime_config_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            (target / "pyproject.toml").write_text("[tool.ruff]\nline-length = 100\n")
            for name in ("accounts", "worker", "nested"):
                (target / name).mkdir()
            (target / "worker" / "requirements.txt").write_text("fastapi\n")
            (target / "worker" / "main.py").write_text("")
            (target / "accounts" / "Dockerfile").write_text("FROM python:3.13\n")
            (target / "accounts" / "application.yaml").write_text(
                "spring:\n  application:\n    name: accounts\n"
            )
            helm = target / "accounts" / "helm"
            helm.mkdir()
            (helm / "application.yaml").write_text("broken: {{ .Values.name }}\n")
            child = target / "accounts" / "child"
            child.mkdir()
            (child / "package.json").write_text("{}")
            (child / "application.yaml").write_text("spring:\n  application:\n    name: child\n")
            (target / "compose.yaml").write_text("""services:
  users-api:
    build: ./accounts
    environment:
      DATABASE_URL: postgresql://db/users
      FROM_ENV: ${SECRET}
    volumes: ["users:/data", "./accounts:/code:ro"]
  remote:
    build: https://example.test/source.git
  external:
    build: ../outside
""")
            services = discover_services(target)
            self.assertEqual({s.root for s in services}, {"accounts", "accounts/child", "worker"})
            self.assertEqual(service_aliases(target, services), {"users-api": {"accounts"}})
            compose = read_compose(target)
            users = next(s for s in compose.services if s.name == "users-api")
            self.assertEqual(users.environment, (("DATABASE_URL", "postgresql://db/users"),))
            self.assertEqual(
                [(v.type, v.target) for v in users.volumes],
                [("volume", "/data"), ("bind", "/code")],
            )
            self.assertTrue(all(s.root is None for s in compose.services if s.name != "users-api"))
            self.assertEqual(
                read_config(target / "accounts"), {"spring.application.name": "accounts"}
            )
            (target / "accounts" / "application.yaml").write_text("spring: [\n")
            with self.assertRaises(ValueError):
                read_config(target / "accounts")

    def test_cached_inventory_and_parent_poms_are_reused_without_narrowing_services(self):
        from collections import Counter

        from orchestrator.core.analysis.cache import ExtractionCache
        from orchestrator.core.discovery.inventory import ModuleRole, project_inventory
        from orchestrator.core.discovery.maven import projects

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "pom.xml").write_text(
                "<project><groupId>example</groupId><artifactId>parent</artifactId>"
                "<version>1</version><packaging>pom</packaging>"
                "<properties><shared.name>shared</shared.name><lib.version>1.2.3</lib.version></properties>"
                "</project>"
            )
            for name in ("api", "shared", "unknown"):
                java = root / name / "src/main/java"
                java.mkdir(parents=True)
                dependency = (
                    "<dependencies><dependency><groupId>example</groupId>"
                    "<artifactId>${shared.name}</artifactId><version>${lib.version}</version>"
                    "</dependency></dependencies>"
                    if name == "api"
                    else ""
                )
                (root / name / "pom.xml").write_text(
                    "<project><parent><groupId>example</groupId><artifactId>parent</artifactId>"
                    f"<version>1</version></parent><artifactId>{name}</artifactId>{dependency}</project>"
                )
            source = root / "api/src/main/java/Application.java"
            source.write_text(
                "@org.springframework.boot.autoconfigure.SpringBootApplication class Application {}"
            )
            (root / "compose.yaml").write_text("services:\n  shared: {build: ./shared}\n")
            cache = ExtractionCache(root)
            raw_read, text_read = Path.read_bytes, Path.read_text
            reads, source_reads = [], []

            def read(path):
                reads.append(path)
                return raw_read(path)

            def text(path, *args, **kwargs):
                source_reads.append(path)
                return text_read(path, *args, **kwargs)

            with patch.object(Path, "read_bytes", read), patch.object(Path, "read_text", text):
                inventory = project_inventory(root, cache=cache)
                self.assertIs(project_inventory(root, cache=cache), inventory)
                self.assertEqual(
                    {s.root for s in discover_services(root, cache=cache)}, {"api", "unknown"}
                )
                self.assertEqual(
                    {s.root for s in discover_services(root, cache=cache)}, {"api", "unknown"}
                )
                parsed = dict(projects(root, cache=cache))
            self.assertEqual(Counter(reads), Counter(root.rglob("pom.xml")))
            self.assertEqual(source_reads.count(source), 1)
            modules = {m.root: m for m in inventory.modules}
            self.assertEqual(
                {name: module.role for name, module in modules.items()},
                {
                    ".": ModuleRole.AGGREGATOR,
                    "api": ModuleRole.APPLICATION,
                    "shared": ModuleRole.LIBRARY,
                    "unknown": ModuleRole.UNKNOWN,
                },
            )
            self.assertEqual(modules["api"].project_dependencies, ("shared",))
            self.assertEqual(modules["shared"].consuming_applications, ("api",))
            self.assertEqual(parsed[root / "api/pom.xml"].dependencies[0].version, "1.2.3")
            self.assertEqual(
                {s.root for s in discover_services(root)}, {"api", "shared", "unknown"}
            )

    def test_inventory_caches_are_root_local_and_direct_calls_remain_fresh(self):
        from orchestrator.core.analysis.cache import ExtractionCache
        from orchestrator.core.discovery.inventory import project_inventory

        with tempfile.TemporaryDirectory() as directory:
            roots = [Path(directory) / name for name in ("candidate", "baseline")]
            for root, version in zip(roots, ("3.4.1", "3.5.9"), strict=True):
                root.mkdir()
                (root / "build.gradle.kts").write_text(
                    f'plugins {{ id("org.springframework.boot") version "{version}" }}'
                )
            candidate, baseline = roots
            current_cache, old_cache = ExtractionCache(candidate), ExtractionCache(baseline)
            current = project_inventory(candidate, cache=current_cache)
            old = project_inventory(baseline, cache=old_cache)
            self.assertEqual(current.modules[0].framework_version, "3.4.1")
            self.assertEqual(old.modules[0].framework_version, "3.5.9")
            other_root = project_inventory(baseline, cache=current_cache)
            self.assertEqual(other_root, old)
            self.assertIsNot(other_root, old)
            self.assertIs(project_inventory(baseline, cache=current_cache), other_root)
            self.assertIs(project_inventory(candidate, cache=current_cache), current)
            self.assertIs(project_inventory(baseline, cache=old_cache), old)
            self.assertIsNot(current, old)
            (candidate / "build.gradle.kts").write_text(
                'plugins { id("org.springframework.boot") version "3.6.0" }'
            )
            self.assertEqual(project_inventory(candidate).modules[0].framework_version, "3.6.0")
            self.assertEqual(current.modules[0].framework_version, "3.4.1")


class SourceBackedDiscoveryTests(unittest.TestCase):
    def test_cached_non_jvm_roots_use_local_build_evidence(self):
        from orchestrator.core.analysis.cache import ExtractionCache

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, entry in (
                ("voucher", "server.py"),
                ("avatar", "app.py"),
                ("news", "src/main.go"),
            ):
                source = root / name / entry
                source.parent.mkdir(parents=True)
                source.write_text("")
                (root / name / "Dockerfile").write_text("FROM scratch\n")
            dashboard = root / "dashboard"
            dashboard.mkdir()
            (dashboard / "nginx.conf").write_text("events {}")
            (dashboard / "Dockerfile").write_text("FROM nginx\nCOPY nginx.conf /etc/nginx/\n")
            (root / "unused").mkdir()
            (root / "unused/Dockerfile").write_text("FROM nginx\n")
            self.assertEqual(
                {s.root for s in discover_services(root, cache=ExtractionCache(root.resolve()))},
                {"voucher", "avatar", "news", "dashboard"},
            )


class ReactorMembershipTests(unittest.TestCase):
    def test_maven_modules_outside_the_root_reactor_are_not_services_unless_deployed(self):
        app = (
            "<project><groupId>g</groupId><artifactId>{name}</artifactId><dependencies>"
            "<dependency><groupId>org.springframework.boot</groupId>"
            "<artifactId>spring-boot-starter-web</artifactId></dependency></dependencies></project>"
        )
        main = "@SpringBootApplication\nclass App { public static void main(String[] a) {} }\n"
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            (target / "pom.xml").write_text(
                "<project><groupId>g</groupId><artifactId>root</artifactId><packaging>pom</packaging>"
                "<modules><module>orders</module></modules></project>"
            )
            for name in ("orders", "old-docs/legacy"):
                source = target / name / "src/main/java"
                source.mkdir(parents=True)
                (target / name / "pom.xml").write_text(app.format(name=name.split("/")[-1]))
                (source / "App.java").write_text(main)
            self.assertEqual([s.root for s in discover_services(target)], ["orders"])
            (target / "compose.yml").write_text(
                "services:\n  legacy:\n    build: ./old-docs/legacy\n"
            )
            self.assertEqual(
                [s.root for s in discover_services(target)], ["old-docs/legacy", "orders"]
            )
            (target / "compose.yml").unlink()
            pom = target / "old-docs/legacy/pom.xml"
            pom.write_text(
                pom.read_text().replace(
                    "</dependencies>",
                    "</dependencies><build><plugins><plugin><groupId>org.springframework.boot</groupId>"
                    "<artifactId>spring-boot-maven-plugin</artifactId></plugin></plugins></build>",
                )
            )
            self.assertEqual(
                [s.root for s in discover_services(target)], ["old-docs/legacy", "orders"]
            )
