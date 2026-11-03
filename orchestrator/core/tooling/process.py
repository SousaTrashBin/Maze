"""Capture a short-lived analyzer process and reap it on interruption."""

import asyncio
from collections.abc import Mapping
from pathlib import Path
from typing import BinaryIO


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
        )
    )
    try:
        process = await asyncio.shield(creation)
    except asyncio.CancelledError:
        process = await creation
        if process.returncode is None:
            process.kill()
        await process.communicate()
        raise
    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError):
        if process.returncode is None:
            process.kill()
        await process.communicate()
        raise
    return process.returncode, stdout or b""
