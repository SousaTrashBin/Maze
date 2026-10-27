"""Resource limits must bound actual processes and preserve cancellation."""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.analysis.cache import ExtractionCache, extraction_scope
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.application import ApplicationModel
from orchestrator.core.communication.http import RestExtraction
from orchestrator.core.contracts.protobuf import ProtoBundle
from orchestrator.core.tooling.execution import Execution, execution_scope, ordered_map
from orchestrator.core.tooling.toolchain import run_tool


class ExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_shared_limit_order_and_diagnostics(self):
        active = peak = 0
        create = asyncio.create_subprocess_exec

        async def spawn(*args, **kwargs):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            child = await create(*args, **kwargs)
            return child

        async def run(value):
            nonlocal active
            try:
                return await run_tool("probe", str(value))
            finally:
                active -= 1

        with tempfile.TemporaryDirectory() as directory:
            with (
                patch.dict(
                    os.environ, {"MAZE_ANALYZER_WORKERS": "2", "MAZE_TIMINGS_DIR": directory}
                ),
                patch(
                    "orchestrator.core.tooling.toolchain.tool_command",
                    return_value=(
                        sys.executable,
                        "-c",
                        "import sys,time; time.sleep(.05); print(sys.argv[1])",
                    ),
                ),
                patch(
                    "orchestrator.core.tooling.toolchain.asyncio.create_subprocess_exec",
                    side_effect=spawn,
                ),
                execution_scope(Execution()),
            ):
                results = await ordered_map(run, tuple(range(5)))
            self.assertEqual([int(r) for r in results], list(range(5)))
            self.assertEqual(peak, 2)
            records = [
                json.loads(line)
                for p in Path(directory).glob("*.jsonl")
                for line in p.read_text().splitlines()
            ]
            self.assertEqual(len(records), 5)
            self.assertTrue(all(r["status"] == "ok" and r["name"] == "tool.probe" for r in records))

        active = peak = 0
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with (
                patch.dict(os.environ, {"MAZE_ANALYZER_WORKERS": "2"}),
                patch(
                    "orchestrator.core.tooling.toolchain.tool_command",
                    return_value=(
                        sys.executable,
                        "-c",
                        "import sys,time; time.sleep(.05); print(sys.argv[1])",
                    ),
                ),
                patch(
                    "orchestrator.core.tooling.toolchain.asyncio.create_subprocess_exec",
                    side_effect=spawn,
                ),
            ):
                cache = ExtractionCache(root)
                model = ApplicationModel(
                    (), (), (), (), RestExtraction(()), ProtoBundle((), (), False)
                )
                context = AnalysisContext(cache, model=model)

                async def detached(value):
                    with extraction_scope(context.legacy_cache()):
                        return await run(value)

                await asyncio.gather(*(detached(i) for i in range(5)))
            self.assertEqual(peak, 2)

    async def test_failure_cancels_siblings_before_returning(self):
        stopped = asyncio.Event()

        async def run(value):
            if value == 0:
                await asyncio.sleep(0.02)
                raise ValueError("failed work")
            try:
                await asyncio.sleep(60)
            finally:
                stopped.set()

        with patch.dict(os.environ, {"MAZE_ANALYZER_WORKERS": "2"}), execution_scope(Execution()):
            with self.assertRaisesRegex(ValueError, "failed work"):
                await ordered_map(run, (0, 1))
        self.assertTrue(stopped.is_set())

    async def test_invalid_limits_are_rejected(self):
        for value in ("0", "-1", "many"):
            with patch.dict(os.environ, {"MAZE_ANALYZER_WORKERS": value}):
                with self.assertRaisesRegex(ValueError, "MAZE_ANALYZER_WORKERS"):
                    Execution()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with patch.dict(os.environ, {"MAZE_TIMINGS_DIR": str(root / "unsafe")}):
                with self.assertRaisesRegex(ValueError, "outside"):
                    with extraction_scope(ExtractionCache(root)):
                        self.fail("Unsafe diagnostics were accepted")
            self.assertFalse((root / "unsafe").exists())
