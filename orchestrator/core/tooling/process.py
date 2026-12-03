"""Capture a short-lived analyzer process and reap it on interruption."""

import asyncio
import os
import signal
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import BinaryIO

_DRAIN_TIMEOUT_SECONDS = 1


async def _terminate(process: asyncio.subprocess.Process) -> None:
    with suppress(ProcessLookupError):
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        elif process.returncode is None:
            process.kill()
    with suppress(TimeoutError):
        await asyncio.wait_for(process.communicate(), _DRAIN_TIMEOUT_SECONDS)


async def capture(
    *command: str,
    timeout: float,
    cwd: Path | None = None,
    output: BinaryIO | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[int | None, bytes]:
    creation = asyncio.create_task(
        asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE if output is None else output,
            stderr=asyncio.subprocess.PIPE if output is None else asyncio.subprocess.STDOUT,
            cwd=cwd,
            env=env,
            start_new_session=os.name == "posix",
        )
    )
    try:
        process = await asyncio.shield(creation)
    except asyncio.CancelledError:
        process = await creation
        await _terminate(process)
        raise
    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError):
        await _terminate(process)
        raise
    return process.returncode, stdout or b""
