"""Batched analyzers preserve order, reject partial output and reap failed peers."""

import asyncio
import json
import sys
import unittest
from unittest.mock import patch

from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.execution import Execution, execution_scope
from orchestrator.core.tooling.toolchain import run_tool_batch


class ToolBatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_workers_bound_processes_and_results_retain_input_order(self):
        children = []
        create = asyncio.create_subprocess_exec

        async def spawn(*args, **kwargs):
            child = await create(*args, **kwargs)
            children.append(child)
            return child

        code = (
            "import json,sys,time; rows=json.load(open(sys.argv[-1])); time.sleep(.03); "
            "print(json.dumps([{'value':row[0]} for row in rows]))"
        )
        with (
            execution_scope(Execution(workers=2)),
            patch(
                "orchestrator.core.tooling.toolchain.tool_command",
                return_value=(sys.executable, "-c", code),
            ),
            patch(
                "orchestrator.core.tooling.process.asyncio.create_subprocess_exec",
                side_effect=spawn,
            ),
        ):
            result = await run_tool_batch("javaparser", tuple((str(i),) for i in range(7)))
        self.assertEqual([json.loads(row)["value"] for row in result], [str(i) for i in range(7)])
        self.assertEqual(len(children), 2)
        self.assertTrue(all(child.returncode == 0 for child in children))

    async def test_malformed_or_partial_batches_cannot_be_accepted(self):
        for payload in ("invalid", "{}", "[]", "[{},{}]", "[1]"):
            with (
                self.subTest(payload=payload),
                execution_scope(Execution(workers=1)),
                patch(
                    "orchestrator.core.tooling.toolchain.tool_command",
                    return_value=(sys.executable, "-c", "import sys; print(sys.argv[1])", payload),
                ),
            ):
                with self.assertRaises(ScanError):
                    await run_tool_batch("javaparser", (("owned",),))

    async def test_failed_batch_reaps_other_running_batches(self):
        children = []
        create = asyncio.create_subprocess_exec

        async def spawn(*args, **kwargs):
            child = await create(*args, **kwargs)
            children.append(child)
            return child

        code = (
            "import json,sys,time; row=json.load(open(sys.argv[-1]))[0]; "
            "time.sleep(.1 if row[0]=='fail' else 60); sys.exit(1)"
        )
        with (
            execution_scope(Execution(workers=2)),
            patch(
                "orchestrator.core.tooling.toolchain.tool_command",
                return_value=(sys.executable, "-c", code),
            ),
            patch(
                "orchestrator.core.tooling.process.asyncio.create_subprocess_exec",
                side_effect=spawn,
            ),
        ):
            with self.assertRaises(ScanError):
                await run_tool_batch("javaparser", (("fail",), ("slow",)))
        self.assertEqual(len(children), 2)
        self.assertTrue(all(child.returncode is not None for child in children))

    async def test_empty_input_does_not_launch_an_analyzer(self):
        with patch("orchestrator.core.tooling.process.asyncio.create_subprocess_exec") as spawn:
            self.assertEqual(await run_tool_batch("javaparser", ()), ())
        spawn.assert_not_called()
