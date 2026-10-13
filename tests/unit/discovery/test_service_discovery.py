"""Ownership and configuration boundaries without target execution."""

import tempfile
import unittest
from pathlib import Path

from orchestrator.core.discovery.compose import read_compose
from orchestrator.core.discovery.config import read_config
from orchestrator.core.discovery.services import discover_services, service_aliases


class ServiceDiscoveryTests(unittest.TestCase):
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
