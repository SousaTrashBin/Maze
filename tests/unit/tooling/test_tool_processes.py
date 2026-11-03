"""Adapter cancellation and timeouts must reap actual analyzer processes."""

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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
