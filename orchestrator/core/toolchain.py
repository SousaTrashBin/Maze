"""Pinned local analyzer processes with fail-closed output and cancellation handling."""

import asyncio
import hashlib
import json
import os
from pathlib import Path

from orchestrator.core.scanner import ScanError

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / ".tools"
TIMEOUT_SECONDS = 180


def tool_command(name: str) -> tuple[str, ...]:
    try:
        lock_bytes = (ROOT / "toolchain.lock.json").read_bytes()
        installation = json.loads((TOOLS / "installation.json").read_text())
        if installation["lock"] != hashlib.sha256(lock_bytes).hexdigest():
            raise ValueError("Tool lock changed")
        if name == "javaparser":
            lock = json.loads(lock_bytes)
            source_hash = hashlib.sha256(
                (ROOT / "tools/java/MazeJavaFacts.java").read_bytes()
            ).hexdigest()
            if installation["helper_source"] != source_hash:
                raise ValueError("Java helper changed")
            helper = TOOLS / "classes/MazeJavaFacts.class"
            if (
                hashlib.sha256(helper.read_bytes()).hexdigest()
                != installation["identities"]["java_helper"]
            ):
                raise ValueError("Java helper checksum changed")
            for entry in lock["javaparser"]["jars"]:
                if (
                    hashlib.sha256((TOOLS / "lib" / entry["name"]).read_bytes()).hexdigest()
                    != entry["sha256"]
                ):
                    raise ValueError("Java library checksum changed")
            return (
                installation["java"],
                "-cp",
                os.pathsep.join(
                    (
                        str(TOOLS / "classes"),
                        *(
                            str(TOOLS / "lib" / entry["name"])
                            for entry in lock["javaparser"]["jars"]
                        ),
                    )
                ),
                "MazeJavaFacts",
            )
        if name not in {"buf", "oasdiff"}:
            raise ValueError("Unknown analyzer")
        executable = TOOLS / "bin" / name
        if hashlib.sha256(executable.read_bytes()).hexdigest() != installation["identities"][name]:
            raise ValueError("Analyzer checksum changed")
        return (str(executable),)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ScanError(
            f"Pinned {name} installation unavailable or stale; run make setup-tools."
        ) from exc


async def run_tool(name: str, *args: str, accepted: tuple[int, ...] = (0,)) -> bytes:
    process = await asyncio.create_subprocess_exec(
        *tool_command(name),
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), TIMEOUT_SECONDS)
    except (TimeoutError, asyncio.CancelledError):
        if process.returncode is None:
            process.kill()
        await process.communicate()
        raise
    if process.returncode not in accepted:
        raise ScanError(
            f"{name} failed with exit code {process.returncode}; analysis is incomplete."
        )
    if process.returncode == 100 and not stdout.strip():
        raise ScanError(f"{name} failed without structured diagnostics; analysis is incomplete.")
    return stdout


def tool_versions() -> tuple[tuple[str, str], ...]:
    """Read version identities from the committed analyzer lock boundary."""
    lock = json.loads((ROOT / "toolchain.lock.json").read_text())
    return tuple((name, str(lock[name]["version"])) for name in ("oasdiff", "buf", "javaparser"))
