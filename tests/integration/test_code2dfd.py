"""Exercise the installed research engine and portable preparation with real scanners."""

import asyncio
import json
import os
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.discovery.services import Service, discover_services
from orchestrator.core.integrations.code2dfd import extract_code2dfd
from orchestrator.core.tooling.errors import ScanError
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.models import Pillar
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.identity import fingerprint
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support import require_semgrep, tool_environment


def subject(root):
    """Two source-only services with opposite declared MicroProfile client bindings."""
    for name, peer, framework in (
        ("consumer", "provider", "quarkus"),
        ("provider", "consumer", "spring"),
    ):
        directory = root / name
        java = directory / "src/main/java"
        resources = directory / "src/main/resources"
        java.mkdir(parents=True)
        resources.mkdir(parents=True)
        (directory / "pom.xml").write_text(
            '<project xmlns="http://maven.apache.org/POM/4.0.0">'
            f"<modelVersion>4.0.0</modelVersion><artifactId>{name}</artifactId></project>"
        )
        (resources / "application.properties").write_text(
            f"{framework}.application.name={name}\n"
            f"quarkus.rest-client.peer.url=http://{peer}:8080\n"
        )
        if framework == "quarkus":
            source = (
                "package example;\n"
                "import org.eclipse.microprofile.rest.client.inject.RegisterRestClient;\n"
                '@RegisterRestClient(configKey="peer")\n'
                "public interface Peer { String fetch(); }\n"
            )
        else:
            source = (
                "package example;\n"
                "import org.springframework.cloud.openfeign.FeignClient;\n"
                f'@FeignClient(name="{peer}")\n'
                "public interface Peer { String fetch(); }\n"
            )
        (java / "Peer.java").write_text(source)
    (root / "start.py").write_text("raise RuntimeError('Target application executed')\n")


class Code2DFDIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_engine_enriches_graph_and_survives_relocation(self):
        require_semgrep()
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            base = Path(temporary).resolve()
            target = base / "source"
            subject(target)
            before = fingerprint(target)
            prepared = await prepare(target, use_code2dfd=True)
            facts = prepared.model.architecture
            assert facts is not None
            imported = [c for c in prepared.model.calls if c.check_id == "code2dfd.http"]
            self.assertEqual(
                {(c.source, c.destination) for c in imported},
                {("consumer", "provider"), ("provider", "consumer")},
            )
            self.assertEqual({c.line for c in imported}, {3})
            self.assertNotIn("http://", json.dumps(facts.to_dict()))
            self.assertEqual(fingerprint(target), before)
            self.assertTrue(facts.coverage)
            prepared.save(base / "prepared")
            self.assertTrue((base / "prepared/architecture.json").is_file())
            shutil.copytree(target, base / "relocated")
            loaded = PreparedAnalysis.load(base / "prepared", base / "relocated")
            self.assertEqual(loaded.model.architecture, facts)
            self.assertEqual(loaded.preparation_fingerprint, prepared.preparation_fingerprint)
            with patch(
                "orchestrator.core.communication.topology.extract_code2dfd",
                side_effect=AssertionError("Saved facts must not rerun the engine"),
            ):
                report = await analyze(loaded, Pillar.LOGICAL)
            assert report.analysis is not None
            self.assertTrue(
                any(
                    r.check_id == "graph.cyclic_dependency" and r.violations
                    for r in report.analysis.results
                )
            )
            for damaged in (replace(facts, revision="wrong"), replace(facts, coverage=())):
                with self.subTest(damaged=damaged.revision), self.assertRaises(ValueError):
                    replace(loaded, model=replace(loaded.model, architecture=damaged)).verify()
            with self.assertRaises(ValueError):
                replace(
                    loaded,
                    model=replace(
                        loaded.model,
                        calls=tuple(c for c in loaded.model.calls if c.check_id != "code2dfd.http"),
                    ),
                ).verify()

    async def test_engine_failure_and_timeout_are_not_clean_scans(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary).resolve()
            (target / "pom.xml").write_text("<project>")
            with self.assertRaises(ScanError):
                await extract_code2dfd(target, (Service("app", "."),))
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary).resolve()
            subject(target)
            with patch("orchestrator.core.tooling.toolchain.TIMEOUT_SECONDS", 0.001):
                with self.assertRaises(TimeoutError):
                    await extract_code2dfd(target, discover_services(target))
            task = asyncio.create_task(extract_code2dfd(target, discover_services(target)))
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
