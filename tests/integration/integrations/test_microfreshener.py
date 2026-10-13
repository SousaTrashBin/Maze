"""Real upstream detectors consume verified Spring/Quarkus facts and preserve gaps."""

import asyncio
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.toolchain import TOOLS, run_tool, tool_command
from orchestrator.pipeline.microfreshener import run_pilot
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.identity import fingerprint
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from tests.support.environment import tool_environment
from tests.support.paths import PROJECT_ROOT

CORPUS = PROJECT_ROOT / "tests/fixtures/labeled/cross-service"


class MicroFreshenerTests(unittest.IsolatedAsyncioTestCase):
    async def test_selected_helm_context_does_not_inherit_compose_storage(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            root = Path(temporary).resolve()
            target = root / "source"
            selections = []
            for service, framework in (("alpha", "spring"), ("beta", "quarkus")):
                config = target / service / "src/main/resources/application.properties"
                config.parent.mkdir(parents=True)
                config.write_text(f"{framework}.application.name={service}\n")
                (target / service / "build.gradle").write_text("// Static service marker\n")
                selections.append(
                    dict(
                        root=service,
                        framework=framework,
                        profile="prod",
                        config_files=[config.relative_to(target).as_posix()],
                        environment={},
                    )
                )
            (target / "compose.yaml").write_text(
                "services:\n"
                + "".join(
                    f'  {service}:\n    build: ./{service}\n    environment:\n      PLATFORM_DB: /data/app.db\n    volumes: ["./shared:/data"]\n'
                    for service in ("alpha", "beta")
                )
            )
            (target / "helm.values.yaml").write_text("storage: unspecified\n")
            for name, source in (("compose", "compose.yaml"), ("helm", "helm.values.yaml")):
                (target / f"{name}.json").write_text(
                    json.dumps(
                        dict(
                            schema_version=1,
                            name=name,
                            sources=[source],
                            services=selections,
                            routes=[],
                        )
                    )
                )
            for name in ("compose", "helm"):
                prepared = await prepare(target, deployment_manifest=target / f"{name}.json")
                output = root / name
                self.assertEqual(await run_pilot(prepared, output), 0)
                data = json.loads((output / "microfreshener.json").read_text())
                self.assertEqual(data["deployment_context_name"], name)
                self.assertEqual(len(data["results"][0]["violations"]), int(name == "compose"))
                if name == "helm":
                    gaps = [
                        c
                        for c in data["results"][0]["coverage"]
                        if "outside the selected deployment" in c["detail"]
                    ]
                    self.assertEqual(len(gaps), 2)
                    self.assertEqual(data["native"]["violations"], [])

    async def test_shared_and_isolated_framework_declarations_reuse_prepared_scans(self):
        for case in ("database-isolated", "database-shared"):
            with (
                tempfile.TemporaryDirectory() as temporary,
                patch.dict(os.environ, tool_environment()),
            ):
                root = Path(temporary).resolve()
                target = root / "source"
                shutil.copytree(CORPUS / case, target)
                if case == "database-shared":
                    for service in ("consumer", "producer"):
                        properties = target / service / "src/main/resources/application.properties"
                        credentials = "alice:secret@" if service == "consumer" else ""
                        properties.write_text(
                            properties.read_text().replace(
                                "jdbc:postgresql://data:5432/orders",
                                f"jdbc:postgresql://{credentials}data:5432/orders?password=querySecret",
                            )
                        )
                java = target / "consumer/src/main/java/Peer.java"
                java.parent.mkdir(parents=True, exist_ok=True)
                java.write_text(
                    '@org.springframework.cloud.openfeign.FeignClient(name="producer", url="http://producer") interface Peer { @GetMapping("/items") String get(); }'
                )
                java = target / "producer/src/main/java/Peer.java"
                java.parent.mkdir(parents=True, exist_ok=True)
                java.write_text(
                    '@org.eclipse.microprofile.rest.client.inject.RegisterRestClient(configKey="peer") @Path("/items") interface Peer { @GET String get(); }'
                )
                properties = target / "producer/src/main/resources/application.properties"
                properties.write_text(
                    properties.read_text() + "\npeer/mp-rest/url=http://consumer\n"
                )
                before = fingerprint(target)
                prepared = await prepare(target)
                prepared.save(root / "prepared")
                restored = PreparedAnalysis.load(root / "prepared", target)
                payloads = []

                async def capture(*args, payloads=payloads, **kwargs):
                    payloads.append(json.loads(Path(args[2]).read_text()))
                    return await run_tool(*args, **kwargs)

                with (
                    patch(
                        "orchestrator.core.integrations.microfreshener.adapter.run_tool",
                        side_effect=capture,
                    ),
                    patch(
                        "orchestrator.core.tooling.semgrep._scan", new_callable=AsyncMock
                    ) as scanner,
                ):
                    self.assertEqual(
                        await run_pilot(restored, root / "pilot", ("shared-persistency",)), 0
                    )
                    scanner.assert_not_awaited()
                data = json.loads((root / "pilot/microfreshener.json").read_text())
                self.assertEqual(data["preparation_fingerprint"], prepared.preparation_fingerprint)
                self.assertEqual(data["selected_detectors"], ["shared-persistency"])
                self.assertEqual(
                    data["comparison"],
                    {
                        "matched": int(case == "database-shared"),
                        "native_only": 0,
                        "microfreshener_only": 0,
                    },
                )
                self.assertFalse(data["coverage_complete"])
                self.assertEqual(len(data["results"]), 9)
                self.assertTrue(
                    all(
                        r["status"] == "SKIPPED" and r["skipped_reason"] and not r["violations"]
                        for r in data["results"][1:]
                    )
                )
                self.assertEqual(
                    len(data["refactoring_suggestions"]), 3 if case == "database-shared" else 0
                )
                serialized = (
                    json.dumps(data)
                    + (root / "pilot/summary.md").read_text()
                    + json.dumps(payloads)
                )
                for secret in ("alice", "secret", "querySecret"):
                    self.assertNotIn(secret, serialized)
                self.assertTrue(
                    any(
                        link["target"].startswith("service-")
                        for link in payloads[0]["model"]["links"]
                    )
                )
                self.assertTrue(
                    all(
                        link[k] is None
                        for link in payloads[0]["model"]["links"]
                        for k in ("timeout", "circuit_breaker", "dynamic_discovery")
                    )
                )
                self.assertFalse((root / "pilot/report.json").exists())
                self.assertEqual(fingerprint(target), before)
                with self.assertRaisesRegex(ValueError, "already exists"):
                    await run_pilot(restored, root / "pilot", ("shared-persistency",))

    async def test_failures_are_incomplete_and_cancellation_never_writes_a_report(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            root = Path(temporary).resolve()
            target = root / "source"
            shutil.copytree(CORPUS / "database-shared", target)
            prepared = await prepare(target)
            for index, error in enumerate(
                (ScanError("Engine unavailable"), TimeoutError("Timed out"))
            ):
                output = root / f"failure-{index}"
                with patch(
                    "orchestrator.core.integrations.microfreshener.adapter.run_tool",
                    side_effect=error,
                ):
                    self.assertEqual(await run_pilot(prepared, output), 1)
                data = json.loads((output / "microfreshener.json").read_text())
                self.assertEqual(data["results"][0]["status"], "INCOMPLETE")
                self.assertIsNone(data["comparison"])
                self.assertIsNone(data["evidence_fingerprint"])
                self.assertEqual(data["refactoring_suggestions"], [])
            with patch(
                "orchestrator.core.integrations.microfreshener.adapter.run_tool",
                side_effect=asyncio.CancelledError,
            ):
                with self.assertRaises(asyncio.CancelledError):
                    await run_pilot(prepared, root / "cancelled")
            self.assertFalse((root / "cancelled").exists())

    async def test_dynamic_database_destinations_do_not_become_shared_edges(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(os.environ, tool_environment() | {"DB_HOST": "data"}),
        ):
            root = Path(temporary).resolve()
            target = root / "source"
            shutil.copytree(CORPUS / "database-shared", target)
            for service in ("consumer", "producer"):
                path = target / service / "src/main/resources/application.properties"
                path.write_text(path.read_text().replace("//data:", "//${DB_HOST}:"))
            self.assertEqual(await run_pilot(await prepare(target), root / "pilot"), 0)
            result = json.loads((root / "pilot/microfreshener.json").read_text())["results"][0]
            self.assertEqual(result["violations"], [])
            self.assertEqual(
                sum(c["reason"] == "DYNAMIC_DESTINATION" for c in result["coverage"]), 2
            )


class MicroFreshenerInstallationTests(unittest.TestCase):
    def test_changed_fork_sources_cannot_reuse_the_pinned_installation(self):
        with tempfile.TemporaryDirectory() as temporary:
            tools = Path(temporary).resolve()
            shutil.copyfile(TOOLS / "installation.json", tools / "installation.json")
            shutil.copytree(TOOLS / "microfreshener", tools / "microfreshener", symlinks=True)
            with patch("orchestrator.core.tooling.toolchain.TOOLS", tools):
                self.assertIn(str(tools / "microfreshener"), tool_command("microfreshener")[-1])
                path = tools / "microfreshener/maze_headless.py"
                path.write_text(path.read_text() + "\n# Changed engine\n")
                with self.assertRaises(ScanError):
                    tool_command("microfreshener")
