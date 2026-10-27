"""Run unittest unchanged or schedule isolated modules across bounded workers."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import sys
import tempfile
import unittest
from collections.abc import Iterator
from pathlib import Path
from time import perf_counter
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def cases(suite: unittest.TestSuite) -> Iterator[unittest.TestCase]:
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from cases(item)
        else:
            yield item


class TimedResult(unittest.TextTestResult):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.test_seconds: dict[str, float] = {}
        self.started = 0.0

    def startTest(self, test: unittest.TestCase) -> None:
        self.started = perf_counter()
        super().startTest(test)

    def stopTest(self, test: unittest.TestCase) -> None:
        self.test_seconds[test.id()] = perf_counter() - self.started
        super().stopTest(test)


def run_suite(suite: unittest.TestSuite) -> dict[str, Any]:
    inventory = sorted(test.id() for test in cases(suite))
    started = perf_counter()
    runner = unittest.TextTestRunner(verbosity=2, resultclass=TimedResult)
    result = runner.run(suite)
    assert isinstance(result, TimedResult)
    return {
        "inventory": inventory,
        "tests_run": result.testsRun,
        "skipped": len(result.skipped),
        "failures": len(result.failures),
        "errors": len(result.errors),
        "expected_failures": len(result.expectedFailures),
        "unexpected_successes": len(result.unexpectedSuccesses),
        "successful": result.wasSuccessful(),
        "seconds": perf_counter() - started,
        "durations": result.test_seconds,
    }


async def parallel(
    modules: dict[str, list[str]], args: argparse.Namespace, previous: dict[str, float]
) -> dict[str, Any]:
    semaphore = asyncio.Semaphore(args.workers)
    children: set[asyncio.subprocess.Process] = set()
    env = {
        **os.environ,
        "MAZE_ANALYZER_WORKERS": "1",
        "MAZE_SEMGREP_JOBS": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    started = perf_counter()

    def terminate(child: asyncio.subprocess.Process) -> None:
        if os.name == "posix":
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        elif child.returncode is None:
            child.kill()

    with tempfile.TemporaryDirectory(prefix="maze-tests-") as directory:

        async def run(module: str) -> dict[str, Any]:
            async with semaphore:
                output = Path(directory) / f"{module}.json"
                with (Path(directory) / f"{module}.log").open("wb") as log:
                    creation = asyncio.create_task(
                        asyncio.create_subprocess_exec(
                            sys.executable,
                            "-m",
                            "scripts.run_tests",
                            str(args.start),
                            "--top-level",
                            str(args.top_level),
                            "--module",
                            module,
                            "--timings",
                            str(output),
                            cwd=ROOT,
                            env=env,
                            stdout=log,
                            stderr=log,
                            start_new_session=os.name == "posix",
                        )
                    )
                    try:
                        child = await asyncio.shield(creation)
                    except asyncio.CancelledError:
                        child = await creation
                        terminate(child)
                        await child.wait()
                        raise
                    children.add(child)
                    try:
                        await child.wait()
                    finally:
                        terminate(child)
                        await child.wait()
                        children.discard(child)
                print((Path(directory) / f"{module}.log").read_text(), end="", flush=True)
                if not output.is_file():
                    raise RuntimeError(
                        f"Test worker {module} exited without a result ({child.returncode})"
                    )
                result = json.loads(output.read_text())
                if result["inventory"] != sorted(modules[module]):
                    raise RuntimeError(f"Test inventory changed in worker {module}")
                if child.returncode != 0:
                    result["successful"] = False
                return result

        ordered = sorted(
            modules, key=lambda name: (-sum(previous.get(i, 0) for i in modules[name]), name)
        )
        tasks = [asyncio.create_task(run(module)) for module in ordered]
        try:
            results = await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for child in tuple(children):
                terminate(child)
                await child.wait()
    return {
        "inventory": sorted(i for r in results for i in r["inventory"]),
        **{
            key: sum(r[key] for r in results)
            for key in (
                "tests_run",
                "skipped",
                "failures",
                "errors",
                "expected_failures",
                "unexpected_successes",
            )
        },
        "successful": all(r["successful"] for r in results),
        "seconds": perf_counter() - started,
        "durations": {i: seconds for r in results for i, seconds in r["durations"].items()},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("start", type=Path)
    parser.add_argument("--top-level", type=Path, default=ROOT)
    parser.add_argument("--workers", type=int, default=os.environ.get("TEST_WORKERS", "1"))
    parser.add_argument("--timings", type=Path)
    parser.add_argument("--module", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("workers must be a positive integer")
    args.workers = min(args.workers, os.process_cpu_count() or 1)
    sys.path.insert(0, str(args.top_level.resolve()))
    loader = unittest.TestLoader()
    suite = (
        loader.loadTestsFromName(args.module)
        if args.module
        else loader.discover(str(args.start), top_level_dir=str(args.top_level))
    )
    previous = {}
    if args.timings and args.timings.is_file():
        try:
            previous = json.loads(args.timings.read_text()).get("durations", {})
            if not isinstance(previous, dict) or any(
                not isinstance(k, str) or not isinstance(v, (int, float)) or v < 0
                for k, v in previous.items()
            ):
                previous = {}
        except (OSError, ValueError, TypeError, AttributeError):
            previous = {}
    if args.timings:
        args.timings.unlink(missing_ok=True)
    if loader.errors:
        for error in loader.errors:
            print(error, file=sys.stderr)
        return 1
    if args.workers == 1 or args.module:
        result = run_suite(suite)
    else:
        modules: dict[str, list[str]] = {}
        for test in cases(suite):
            modules.setdefault(type(test).__module__, []).append(test.id())
        result = asyncio.run(parallel(modules, args, previous))
    result["workers"] = 1 if args.module else args.workers
    if args.timings:
        args.timings.parent.mkdir(parents=True, exist_ok=True)
        args.timings.write_text(json.dumps(result, indent=2) + "\n")
    print(
        f"\nTotal: {result['tests_run']} tests in {result['seconds']:.3f}s; "
        f"workers={result['workers']}; successful={result['successful']}"
    )
    return int(not result["successful"])


if __name__ == "__main__":

    def interrupted(signum: int, frame: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130) from None
