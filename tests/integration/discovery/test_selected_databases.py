"""Real-scanner controls for explicitly selected database configuration."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.discovery.deployment import load_context
from orchestrator.core.discovery.services import discover_services
from orchestrator.core.persistence.databases import extract_databases
from orchestrator.logical_analysis.infrastructure.shared_persistency import (
    SharedPersistencyValidator,
)
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support.environment import require_semgrep, tool_environment


class SelectedDatabaseTests(unittest.IsolatedAsyncioTestCase):
    def subject(self, root, declarations, *, environment=None):
        root.mkdir(parents=True, exist_ok=True)
        (root / "reviewed.yaml").write_text("selected: prod\n")
        selections = []
        for name, framework, files in declarations:
            service = root / name
            service.mkdir()
            (service / "build.gradle").write_text("// Static service marker\n")
            for filename, content in files.items():
                (service / filename).write_text(content)
            selections.append(
                {
                    "root": name,
                    "framework": framework,
                    "profile": "prod",
                    "config_files": [f"{name}/{filename}" for filename in files],
                    "environment": (environment or {}).get(name, {}),
                }
            )
        manifest = root / "context.json"
        manifest.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "name": "prod",
                    "sources": ["reviewed.yaml"],
                    "services": selections,
                    "routes": [],
                }
            )
        )
        return manifest

    async def facts(self, root, manifest):
        cache = ExtractionCache(root, deployment_context=load_context(root, manifest))
        return await extract_databases(root, discover_services(root, cache=cache), cache=cache)

    async def test_selected_profiles_do_not_share_unselected_defaults(self):
        require_semgrep()
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            root = Path(temporary).resolve()
            manifest = self.subject(
                root,
                (
                    (
                        "orders",
                        "spring",
                        {
                            "application.properties": "spring.datasource.url=jdbc:postgresql://data/default\n",
                            "application-prod.properties": "spring.datasource.url=jdbc:postgresql://data/orders\n",
                        },
                    ),
                    (
                        "payments",
                        "quarkus",
                        {
                            "application.properties": (
                                "quarkus.datasource.jdbc.url=jdbc:postgresql://data/default\n"
                                "%dev.quarkus.datasource.jdbc.url=jdbc:postgresql://data/development\n"
                                "%prod.quarkus.datasource.jdbc.url=jdbc:postgresql://data/payments\n"
                            ),
                        },
                    ),
                ),
            )
            facts = await self.facts(root, manifest)
            self.assertEqual(
                {(r.service, r.identity) for r in facts.references},
                {
                    ("orders", "postgres://data:5432/orders"),
                    ("payments", "postgres://data:5432/payments"),
                },
            )
            self.assertFalse(SharedPersistencyValidator().validate_facts(facts).violations)

    async def test_environment_override_survives_prepared_relocation_without_credentials(self):
        require_semgrep()
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            base = Path(temporary).resolve()
            root = base / "source"
            manifest = self.subject(
                root,
                tuple(
                    (
                        name,
                        "spring",
                        {
                            "application.properties": f"spring.datasource.url=jdbc:postgresql://data/{name}\n"
                        },
                    )
                    for name in ("orders", "payments")
                ),
                environment={
                    name: {
                        "SPRING_DATASOURCE_URL": "jdbc:postgresql://alice:secret-only-in-input@data/shared?password=another-secret"
                    }
                    for name in ("orders", "payments")
                },
            )
            cache = ExtractionCache(root, deployment_context=load_context(root, manifest))
            native = await SharedPersistencyValidator().validate_context(AnalysisContext(cache))
            self.assertEqual(len(native.warnings), 1)
            self.assertIn("postgres://data:5432/shared", native.warnings[0].issue)
            self.assertNotIn("secret", json.dumps(native.to_dict()))
            prepared = await prepare(
                root,
                deployment_manifest=manifest,
                extraction_mode=ExtractionMode.NATIVE,
                generate_providers=False,
            )
            bundle = base / "prepared"
            prepared.save(bundle)
            self.assertNotIn("secret", json.dumps(prepared.to_dict()))
            relocated = base / "relocated"
            shutil.copytree(root, relocated)
            loaded = PreparedAnalysis.load(bundle, relocated)
            restored = await SharedPersistencyValidator().validate_context(
                loaded.analysis_context()
            )
            self.assertEqual(restored, native)

    async def test_conflicting_values_and_omitted_environment_remain_unknown(self):
        require_semgrep()
        for name, content, selected_env in (
            (
                "conflict",
                "spring.datasource.url=jdbc:postgresql://first/shared\n"
                "spring.datasource.url=jdbc:postgresql://second/shared\n",
                {},
            ),
            (
                "omitted-default",
                "spring.datasource.url=${DB_URL:jdbc:postgresql://default/shared}\n",
                {},
            ),
            (
                "unresolved-pool-setting",
                "spring.datasource.hikari.jdbc-url=${DB_URL}\n",
                {},
            ),
        ):
            with (
                self.subTest(name=name),
                tempfile.TemporaryDirectory() as temporary,
                patch.dict(
                    os.environ,
                    {**tool_environment(), "DB_URL": "jdbc:postgresql://analyzer-host/shared"},
                ),
            ):
                root = Path(temporary).resolve()
                manifest = self.subject(
                    root,
                    (("orders", "spring", {"application.properties": content}),),
                    environment={"orders": selected_env},
                )
                facts = await self.facts(root, manifest)
                self.assertEqual(facts.references, ())
                self.assertTrue(facts.coverage)
                self.assertTrue(all(issue.file.startswith("orders/") for issue in facts.coverage))
                self.assertNotIn("analyzer-host", str(facts))

    async def test_explicitly_absent_environment_allows_placeholder_default(self):
        require_semgrep()
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            root = Path(temporary).resolve()
            manifest = self.subject(
                root,
                (
                    (
                        "orders",
                        "spring",
                        {
                            "application.properties": "spring.datasource.url=${DB_URL:jdbc:postgresql://data/default}\n"
                        },
                    ),
                ),
                environment={"orders": {"DB_URL": None}},
            )
            facts = await self.facts(root, manifest)
            self.assertEqual(
                {(r.service, r.identity) for r in facts.references},
                {("orders", "postgres://data:5432/default")},
            )
