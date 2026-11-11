"""Invocation-scoped resource limits and optional performance diagnostics."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from time import perf_counter


def positive_environment(name: str, default: int | None = None) -> int | None:
    value = os.environ.get(name)
    if value is None:
        return default
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a positive integer") from exc
    if parsed < 1:
        raise ValueError(f"{name} must be a positive integer")
    return parsed


@dataclass(frozen=True, slots=True)
class ValidatedTool:
    command: tuple[str, ...]
    identity: str


@dataclass(slots=True)
class Execution:
    workers: int | None = field(
        default_factory=lambda: positive_environment(
            "MAZE_ANALYZER_WORKERS", min(4, os.process_cpu_count() or 1)
        )
    )
    timings_directory: Path | None = field(default=None, kw_only=True)
    semaphore: asyncio.Semaphore | None = field(init=False)
    validated_tools: dict[str, ValidatedTool] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        if self.workers is not None and self.workers < 1:
            raise ValueError("MAZE_ANALYZER_WORKERS must be a positive integer")
        positive_environment("MAZE_SEMGREP_JOBS")
        self.semaphore = asyncio.Semaphore(self.workers) if self.workers else None


CURRENT_EXECUTION: ContextVar[Execution | None] = ContextVar("execution", default=None)


@contextmanager
def execution_scope(execution: Execution | None = None) -> Iterator[Execution]:
    parent = CURRENT_EXECUTION.get()
    selected = execution or parent or Execution()
    token = CURRENT_EXECUTION.set(selected)
    try:
        yield selected
    finally:
        CURRENT_EXECUTION.reset(token)
        if selected is not parent:
            selected.validated_tools.clear()


def verify_timing_location(root: Path) -> None:
    execution = CURRENT_EXECUTION.get()
    if directory := (
        os.environ.get("MAZE_TIMINGS_DIR")
        or (execution.timings_directory if execution is not None else None)
    ):
        if Path(directory).resolve().is_relative_to(root.resolve()):
            raise ValueError("MAZE_TIMINGS_DIR must be outside candidate and baseline sources")


@contextmanager
def timed(name: str, *, queued_seconds: float = 0) -> Iterator[None]:
    execution = CURRENT_EXECUTION.get()
    directory = os.environ.get("MAZE_TIMINGS_DIR") or (
        execution.timings_directory if execution is not None else None
    )
    started = perf_counter()
    status = "ok"
    try:
        yield
    except BaseException:
        status = "failed"
        raise
    finally:
        if directory:
            try:
                output = Path(directory)
                output.mkdir(parents=True, exist_ok=True)
                record = {
                    "name": name,
                    "started_seconds": started,
                    "seconds": perf_counter() - started,
                    "queued_seconds": queued_seconds,
                    "status": status,
                    "pid": os.getpid(),
                }
                with (output / f"{os.getpid()}.jsonl").open("a") as stream:
                    stream.write(json.dumps(record) + "\n")
            except OSError:
                # Diagnostics must not replace the original failure or cancellation.
                if status == "ok":
                    raise


@asynccontextmanager
async def analyzer_slot(name: str) -> AsyncIterator[None]:
    with execution_scope() as execution:
        queued = perf_counter()
        if execution.semaphore is not None:
            await execution.semaphore.acquire()
        try:
            with timed(f"tool.{name}", queued_seconds=perf_counter() - queued):
                yield
        finally:
            if execution.semaphore is not None:
                execution.semaphore.release()


async def ordered_map[T, R](
    function: Callable[[T], Awaitable[R]], values: Sequence[T]
) -> tuple[R, ...]:
    """Preserve input order and reap sibling tasks before propagating a failure."""
    with execution_scope() as execution:
        if execution.workers is None or execution.workers == 1:
            return tuple([await function(value) for value in values])
        semaphore = asyncio.Semaphore(execution.workers)

        async def run(value: T) -> R:
            async with semaphore:
                return await function(value)

        tasks = [asyncio.create_task(run(value)) for value in values]
        try:
            return tuple(await asyncio.gather(*tasks))
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise


async def parallel_pair[A, B](
    first: Callable[[], Awaitable[A]], second: Callable[[], Awaitable[B]]
) -> tuple[A, B]:
    """Overlap independent stages within the shared analyzer budget."""
    with execution_scope() as execution:
        if execution.workers is None or execution.workers == 1:
            return await first(), await second()
        tasks = (asyncio.ensure_future(first()), asyncio.ensure_future(second()))
        try:
            left, right = await asyncio.gather(*tasks)
            return left, right
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
