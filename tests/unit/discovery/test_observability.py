"""Local observability facts require version, ownership and configuration witnesses."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.discovery.config import read_config
from orchestrator.core.discovery.deployment import DeploymentContext, ServiceContext
from orchestrator.core.discovery.inventory import project_inventory
from orchestrator.core.discovery.observability import ObservabilityKind, observability_declarations
from orchestrator.core.discovery.services import Service


class ObservabilityTests(unittest.TestCase):
    def fixture(self, root):
        (root / "api").mkdir()
        (root / "pom.xml").write_text("""<project><modelVersion>4.0.0</modelVersion>
          <parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId><version>1.5.3.RELEASE</version></parent>
          <groupId>example</groupId><artifactId>parent</artifactId><version>1</version><packaging>pom</packaging><dependencies><dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId></dependency></dependencies></project>""")
        (root / "api/pom.xml").write_text("""<project><modelVersion>4.0.0</modelVersion>
          <parent><groupId>example</groupId><artifactId>parent</artifactId><version>1</version></parent><artifactId>api</artifactId></project>""")
        (root / "api/application.properties").write_text(
            "# local config\nlogging.file=/var/log/api.log\n"
        )
        (root / "monitor").mkdir()
        (root / "monitor/Dockerfile").write_text(
            "FROM prom/prometheus:v2.4.2\nADD prometheus.yml /etc/prometheus/\n"
        )
        (root / "monitor/prometheus.yml").write_text(
            "scrape_configs:\n- job_name: app\n  static_configs:\n  - targets: ['api:8080']\n"
        )
        (root / "docker-compose.yml").write_text(
            "services:\n  api:\n    build: ./api\n  monitor:\n    build: ./monitor\n"
        )

    def extract(self, root, *, context=None):
        cache = ExtractionCache(root, deployment_context=context)
        modules = project_inventory(root, cache=cache).modules
        files = {
            path.relative_to(root).as_posix(): path.read_text()
            for path in root.rglob("*")
            if path.is_file()
        }
        return observability_declarations(
            root,
            files,
            (Service("api", "api"),),
            modules,
            {"api": read_config(root / "api", cache=cache)},
            cache,
        )

    def test_unrelated_compose_failure_does_not_add_observability_gap(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.fixture(root)
            (root / "monitor/Dockerfile").write_text("FROM nginx\n")
            (root / "docker-compose.yml").write_text("services: [invalid")
            facts = self.extract(root)
            self.assertEqual(len(facts.declarations), 1)
            self.assertFalse(facts.coverage)

    def test_inherited_boot_file_logging_and_compose_bound_scrape(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.fixture(root)
            inventory = self.extract(root)
            self.assertFalse(inventory.coverage)
            self.assertEqual(
                [(f.kind, f.service, f.file, f.line) for f in inventory.declarations],
                [
                    (ObservabilityKind.LOG_FILE, "api", "api/application.properties", 2),
                    (ObservabilityKind.PROMETHEUS, "api", "monitor/prometheus.yml", 4),
                ],
            )
            self.assertEqual(inventory.declarations[1].witnesses[0].file, "monitor/Dockerfile")

    def test_file_logging_controls_and_selected_precedence(self):
        for content in (
            "# logging.file=/tmp/ignored.log\n",
            "logging.file=\n",
            "logging.file=${LOG_FILE}\n",
            "logging.file=/tmp/a\nlogging.file=/tmp/b\n",
        ):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                self.fixture(root)
                (root / "api/application.properties").write_text(content)
                self.assertFalse(
                    any(
                        f.kind is ObservabilityKind.LOG_FILE
                        for f in self.extract(root).declarations
                    )
                )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.fixture(root)
            (root / "api/application-prod.properties").write_text(
                "logging.file=/var/log/prod.log\n"
            )
            selected = ServiceContext(
                "api", "spring", "prod", ("api/application-prod.properties",), ()
            )
            context = DeploymentContext(root, "selected", "", (), (selected,), (), compose_files=())
            inventory = self.extract(root, context=context)
            self.assertEqual(
                [f.file for f in inventory.declarations], ["api/application-prod.properties"]
            )
            overridden = replace(
                context,
                services=(replace(selected, environment=(("LOGGING_FILE", "/other.log"),)),),
            )
            inventory = self.extract(root, context=overridden)
            self.assertFalse(inventory.declarations)
            self.assertTrue(inventory.coverage)
            (root / "pom.xml").write_text(
                (root / "pom.xml").read_text().replace("1.5.3.RELEASE", "3.2.0")
            )
            self.assertFalse(
                any(f.kind is ObservabilityKind.LOG_FILE for f in self.extract(root).declarations)
            )

    def test_scrape_controls_do_not_invent_collection(self):
        for variant in (
            "self",
            "orphan",
            "ambiguous",
            "malformed",
            "huge-port",
            "orphan-file",
            "command",
            "mount",
            "duplicate-later",
        ):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                self.fixture(root)
                file = root / "monitor/prometheus.yml"
                compose = root / "docker-compose.yml"
                if variant in {"self", "orphan", "huge-port"}:
                    target = {
                        "self": "localhost:9090",
                        "orphan": "missing:8080",
                        "huge-port": "api:" + "9" * 5000,
                    }[variant]
                    file.write_text(file.read_text().replace("api:8080", target))
                elif variant == "duplicate-later":
                    file.write_text(
                        file.read_text()
                        + "- job_name: second\n  static_configs: []\n  static_configs: []\n"
                    )
                elif variant == "malformed":
                    file.write_text("scrape_configs: [invalid\n")
                elif variant == "ambiguous":
                    compose.write_text(
                        compose.read_text()
                        + "  competing:\n    image: app\n    networks:\n      default:\n        aliases: [api]\n"
                    )
                elif variant == "orphan-file":
                    compose.write_text("services:\n  api:\n    build: ./api\n")
                elif variant == "command":
                    compose.write_text(
                        compose.read_text() + "    command: ['--config.file=/other.yml']\n"
                    )
                elif variant == "mount":
                    compose.write_text(
                        compose.read_text() + "    volumes: ['./other:/etc/prometheus']\n"
                    )
                inventory = self.extract(root)
                self.assertFalse(
                    any(f.kind is ObservabilityKind.PROMETHEUS for f in inventory.declarations)
                )
                if variant not in {"self", "orphan-file"}:
                    self.assertTrue(inventory.coverage)
