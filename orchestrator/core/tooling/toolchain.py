"""Pinned local analyzer processes with fail-closed output and cancellation handling."""

import asyncio
import hashlib
import json
import os
import subprocess
from pathlib import Path

from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.execution import analyzer_slot
from orchestrator.core.tooling.java_helpers import java_helper

ROOT = Path(__file__).resolve().parents[3]
TOOLS = ROOT / ".tools"
TIMEOUT_SECONDS = 180


def source_tool_identity(directory: Path) -> str:
    """Bind a source-installed analyzer to its sources, binaries and dependencies."""
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory)
        if any(part in {"__pycache__", ".git", "code2DFD_output"} for part in relative.parts):
            continue
        if (
            ".venv" in relative.parts
            and "site-packages" not in relative.parts
            and relative.as_posix() not in {".venv/pyvenv.cfg", ".venv/bin/python"}
        ):
            continue
        if path.is_file():
            digest.update(relative.as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def tool_command(name: str) -> tuple[str, ...]:
    try:
        lock_bytes = (ROOT / "toolchain.lock.json").read_bytes()
        installation = json.loads((TOOLS / "installation.json").read_text())
        if installation["lock"] != hashlib.sha256(lock_bytes).hexdigest():
            raise ValueError("Tool lock changed")
        if name in {"javaparser", "smallrye"}:
            lock = json.loads(lock_bytes)
            helper = java_helper(name)
            if installation[helper.source_key] != helper.source_fingerprint(ROOT):
                raise ValueError("Java helper changed")
            if helper.class_fingerprint(TOOLS) != installation["identities"][helper.identity_key]:
                raise ValueError("Java helper checksum changed")
            for entry in lock[name]["jars"]:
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
                        str(helper.classes(TOOLS)),
                        *(str(TOOLS / "lib" / entry["name"]) for entry in lock[name]["jars"]),
                    )
                ),
                helper.entry_point,
            )
        if name in {"code2dfd", "microfreshener"}:
            directory = TOOLS / name
            executable = directory / ".venv/bin/python"
            if not executable.is_file() or (
                source_tool_identity(directory) != installation["identities"][name]
            ):
                raise ValueError("Python analyzer source or dependencies changed")
            return (str(executable), "-E", "-B", str(directory / "maze_headless.py"))
        if name == "autooas":
            directory = TOOLS / name
            lock = json.loads(lock_bytes)
            if source_tool_identity(directory) != installation["identities"][name]:
                raise ValueError("AutoOAS source, classes or dependencies changed")
            if not (directory / "classes/at/aau/serg/parsers/MazeMain.class").is_file():
                raise ValueError("AutoOAS entry point is missing")
            return (
                installation["java"],
                "-cp",
                os.pathsep.join(
                    (
                        str(directory / "classes"),
                        *(str(directory / "lib" / entry["name"]) for entry in lock[name]["jars"]),
                    )
                ),
                "at.aau.serg.parsers.MazeMain",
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


async def run_tool(
    name: str, *args: str, accepted: tuple[int, ...] = (0,), cwd: Path | None = None
) -> bytes:
    async with analyzer_slot(name):
        creation = asyncio.create_task(
            asyncio.create_subprocess_exec(
                *tool_command(name),
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=cwd,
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
            raise ScanError(
                f"{name} failed without structured diagnostics; analysis is incomplete."
            )
        return stdout


def tool_versions() -> tuple[tuple[str, str], ...]:
    """Read version identities from the committed analyzer lock boundary."""
    lock = json.loads((ROOT / "toolchain.lock.json").read_text())
    return tuple(
        (name, str(lock[name]["version"]))
        for name in (
            "oasdiff",
            "buf",
            "javaparser",
            "smallrye",
            "code2dfd",
            "autooas",
            "microfreshener",
        )
    )


def java_runtime_version() -> str:
    """Bind JDK reflection evidence to the analyzer JVM, with no target classpath."""
    try:
        process = subprocess.run(
            (tool_command("javaparser")[0], "-version"),
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ScanError("Cannot identify Java analysis runtime; analysis is incomplete") from exc
    lines = (process.stdout + process.stderr).splitlines()
    # JVM launchers can echo JAVA_TOOL_OPTIONS; keep only version/build identity lines.
    identity = " ".join(
        line.strip()
        for line in lines
        if line.startswith(("openjdk version ", "java version "))
        or "Runtime Environment" in line
        and "(build " in line
        or " VM " in line
        and "(build " in line
    )
    if not any(line.startswith(("openjdk version ", "java version ")) for line in lines):
        raise ScanError("Java analysis runtime returned no version identity")
    return identity
