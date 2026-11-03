"""Adapter cancellation and timeouts must reap actual analyzer processes."""

import asyncio
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.toolchain import run_tool, tool_command


class ToolProcessTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_installation_fails_closed(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("orchestrator.core.tooling.toolchain.TOOLS", Path(directory)),
        ):
            with self.assertRaises(ScanError):
                tool_command("oasdiff")

    async def test_timeout_and_cancellation_reap_the_child(self):
        create = asyncio.create_subprocess_exec
        command = (sys.executable, "-c", "import time; time.sleep(60)")
        for cancel in (False, True):
            children = []
            started = asyncio.Event()

            async def spawn(*args, children=children, started=started, **kwargs):
                child = await create(*args, **kwargs)
                children.append(child)
                started.set()
                return child

            with (
                patch("orchestrator.core.tooling.toolchain.tool_command", return_value=command),
                patch(
                    "orchestrator.core.tooling.toolchain.asyncio.create_subprocess_exec",
                    side_effect=spawn,
                ),
                patch(
                    "orchestrator.core.tooling.toolchain.TIMEOUT_SECONDS", 10 if cancel else 0.05
                ),
            ):
                task = asyncio.create_task(run_tool("analyzer-probe"))
                await started.wait()
                if cancel:
                    task.cancel()
                with self.assertRaises(asyncio.CancelledError if cancel else TimeoutError):
                    await task
            self.assertIsNotNone(children[0].returncode)

    async def test_cancellation_during_creation_reaps_the_child(self):
        create = asyncio.create_subprocess_exec
        children = []
        created = asyncio.Event()
        release = asyncio.Event()

        async def spawn(*args, **kwargs):
            child = await create(*args, **kwargs)
            children.append(child)
            created.set()
            await release.wait()
            return child

        with (
            patch(
                "orchestrator.core.tooling.toolchain.tool_command",
                return_value=(sys.executable, "-c", "import time; time.sleep(60)"),
            ),
            patch(
                "orchestrator.core.tooling.toolchain.asyncio.create_subprocess_exec",
                side_effect=spawn,
            ),
        ):
            task = asyncio.create_task(run_tool("analyzer-probe"))
            await created.wait()
            task.cancel()
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertIsNotNone(children[0].returncode)


class ToolTrustScopeTests(unittest.IsolatedAsyncioTestCase):
    def installation(self, root):
        tools = root / ".tools"
        executable = tools / "bin/oasdiff"
        executable.parent.mkdir(parents=True)
        executable.write_bytes(b"test analyzer")
        lock = b"{}"
        (root / "toolchain.lock.json").write_bytes(lock)
        (tools / "installation.json").write_text(
            json.dumps(
                {
                    "lock": hashlib.sha256(lock).hexdigest(),
                    "identities": {"oasdiff": hashlib.sha256(executable.read_bytes()).hexdigest()},
                }
            )
        )
        return tools, executable

    async def test_scoped_dispatch_verifies_once_then_rechecks_identity(self):
        from orchestrator.core.tooling.execution import Execution, execution_scope
        from orchestrator.core.tooling.toolchain import verify_tools

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            tools, executable = self.installation(root)
            read_bytes = Path.read_bytes
            reads = []

            def read(path):
                if path == executable:
                    reads.append(path)
                return read_bytes(path)

            with (
                patch("orchestrator.core.tooling.toolchain.ROOT", root),
                patch("orchestrator.core.tooling.toolchain.TOOLS", tools),
                patch(
                    "orchestrator.core.tooling.toolchain.capture",
                    new=AsyncMock(return_value=(0, b"{}")),
                ),
                patch.object(Path, "read_bytes", read),
                execution_scope(Execution()) as execution,
            ):
                self.assertEqual(await run_tool("oasdiff", "first-service"), b"{}")
                self.assertEqual(await run_tool("oasdiff", "second-service"), b"{}")
                self.assertEqual(len(reads), 1)
                verify_tools(execution)
                self.assertEqual(len(reads), 2)
                receipt = tools / "installation.json"
                metadata = json.loads(receipt.read_text())
                metadata["java"] = "changed runtime provenance"
                receipt.write_text(json.dumps(metadata))
                with self.assertRaises(ScanError):
                    verify_tools(execution)

    async def test_direct_calls_and_reused_scope_objects_revalidate(self):
        from orchestrator.core.tooling.execution import Execution, execution_scope

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            tools, executable = self.installation(root)
            read_bytes = Path.read_bytes
            reads = []

            def read(path):
                if path == executable:
                    reads.append(path)
                return read_bytes(path)

            with (
                patch("orchestrator.core.tooling.toolchain.ROOT", root),
                patch("orchestrator.core.tooling.toolchain.TOOLS", tools),
                patch.object(Path, "read_bytes", read),
            ):
                tool_command("oasdiff")
                tool_command("oasdiff")
                self.assertEqual(len(reads), 2)
                execution = Execution()
                with execution_scope(execution):
                    tool_command("oasdiff")
                    tool_command("oasdiff")
                    self.assertEqual(len(reads), 3)
                self.assertFalse(execution.validated_tools)
                executable.write_bytes(b"changed analyzer")
                with execution_scope(execution), self.assertRaises(ScanError):
                    tool_command("oasdiff")
                with self.assertRaises(ScanError):
                    tool_command("oasdiff")

    async def test_ingestion_cannot_return_a_model_after_used_tool_changes(self):
        from orchestrator.pipeline.ingestion import build_application_model
        from tests.support.models import application_model

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            tools, executable = self.installation(root)
            source = root / "source"
            source.mkdir()
            (source / "Client.java").write_text("class Client {}")

            async def extracted(*args):
                tool_command("oasdiff")
                executable.write_bytes(b"changed after dispatch")
                return application_model()

            with (
                patch("orchestrator.core.tooling.toolchain.ROOT", root),
                patch("orchestrator.core.tooling.toolchain.TOOLS", tools),
                patch("orchestrator.pipeline.ingestion._extract", side_effect=extracted),
            ):
                with self.assertRaises(ScanError):
                    await build_application_model(source)
