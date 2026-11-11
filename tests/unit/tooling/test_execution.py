"""Resource limits must bound actual processes and preserve cancellation."""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.tooling.execution import (
    Execution,
    execution_scope,
    ordered_map,
    parallel_pair,
    timed,
    verify_timing_location,
)
from orchestrator.core.tooling.toolchain import run_tool


class ExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_parallel_pair_propagates_failure_and_reaps_peer(self):
        started, stopped = asyncio.Event(), asyncio.Event()

        async def fail():
            await started.wait()
            raise ValueError("first analysis failed")

        async def peer():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        with execution_scope(Execution(workers=2)):
            with self.assertRaisesRegex(ValueError, "first analysis failed"):
                await asyncio.wait_for(parallel_pair(fail, peer), timeout=2)
        self.assertTrue(stopped.is_set())

    async def test_parallel_pair_honors_serial_execution(self):
        first_completed = False

        async def first():
            nonlocal first_completed
            await asyncio.sleep(0)
            first_completed = True
            return 1

        async def second():
            self.assertTrue(first_completed)
            return "second"

        with execution_scope(Execution(workers=1)):
            self.assertEqual(await parallel_pair(first, second), (1, "second"))

    def test_default_workers_are_cpu_bounded_and_explicit_limits_win(self):
        with patch.dict(os.environ):
            os.environ.pop("MAZE_ANALYZER_WORKERS", None)
            for cpus, expected in ((None, 1), (1, 1), (2, 2), (16, 4)):
                with patch("os.process_cpu_count", return_value=cpus):
                    self.assertEqual(Execution().workers, expected)
            os.environ["MAZE_ANALYZER_WORKERS"] = "1"
            self.assertEqual(Execution().workers, 1)

    def test_invocation_timings_record_failure_and_do_not_leak_to_next_run(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ):
            os.environ.pop("MAZE_TIMINGS_DIR", None)
            output = Path(directory)
            with execution_scope(Execution(timings_directory=output)):
                with execution_scope(), timed("pipeline.capture"):
                    pass
                with self.assertRaises(asyncio.CancelledError), timed("pipeline.java"):
                    raise asyncio.CancelledError
            with timed("outside"):
                pass
            records = [
                json.loads(line)
                for path in output.glob("*.jsonl")
                for line in path.read_text().splitlines()
            ]
            self.assertEqual(
                [(r["name"], r["status"]) for r in records],
                [("pipeline.capture", "ok"), ("pipeline.java", "failed")],
            )
            self.assertTrue(all(r["seconds"] >= 0 for r in records))
            self.assertLessEqual(records[0]["started_seconds"], records[1]["started_seconds"])

    def test_timing_write_failure_preserves_cancellation_and_other_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "file"
            output.touch()
            with patch.dict(os.environ, {"MAZE_TIMINGS_DIR": str(output)}):
                for failure in (asyncio.CancelledError, ValueError):
                    with self.assertRaises(failure), timed("failed"):
                        raise failure
                with self.assertRaises(OSError), timed("completed"):
                    pass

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
                with execution_scope(Execution(workers=2)):
                    await asyncio.gather(*(run(i) for i in range(5)))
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
                    verify_timing_location(root)
            self.assertFalse((root / "unsafe").exists())
