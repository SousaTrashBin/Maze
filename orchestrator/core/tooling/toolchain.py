"""Pinned local analyzer processes with fail-closed output and cancellation handling."""

import asyncio as asyncio
import hashlib
import json
import os
import platform
import subprocess
import tempfile
from importlib.metadata import version
from pathlib import Path

from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.execution import (
    CURRENT_EXECUTION,
    Execution,
    ValidatedTool,
    analyzer_slot,
    execution_scope,
    ordered_map,
)
from orchestrator.core.tooling.java_helpers import java_helper
from orchestrator.core.tooling.process import capture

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


def _validated_tool(name: str) -> ValidatedTool:
    try:
        lock_bytes = (ROOT / "toolchain.lock.json").read_bytes()
        receipt = (TOOLS / "installation.json").read_text()
        installation = json.loads(receipt)
        identity = hashlib.sha256(lock_bytes + b"\0" + receipt.encode()).hexdigest()
        if installation["lock"] != hashlib.sha256(lock_bytes).hexdigest():
            raise ValueError("Tool lock changed")
        if name == "javaparser":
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
            return ValidatedTool(
                (
                    installation["java"],
                    *JVM_OUTPUT_TO_STDERR,
                    "-cp",
                    os.pathsep.join(
                        (
                            str(helper.classes(TOOLS)),
                            *(str(TOOLS / "lib" / entry["name"]) for entry in lock[name]["jars"]),
                        )
                    ),
                    helper.entry_point,
                ),
                identity,
            )
        if name == "code2dfd":
            directory = TOOLS / name
            executable = directory / ".venv/bin/python"
            if not executable.is_file() or (
                source_tool_identity(directory) != installation["identities"][name]
            ):
                raise ValueError("Python analyzer source or dependencies changed")
            return ValidatedTool(
                (str(executable), "-E", "-B", str(directory / "maze_headless.py")), identity
            )
        if name == "autooas":
            directory = TOOLS / name
            lock = json.loads(lock_bytes)
            if source_tool_identity(directory) != installation["identities"][name]:
                raise ValueError("AutoOAS source, classes or dependencies changed")
            if not (directory / "classes/at/aau/serg/parsers/MazeMain.class").is_file():
                raise ValueError("AutoOAS entry point is missing")
            return ValidatedTool(
                (
                    installation["java"],
                    *JVM_OUTPUT_TO_STDERR,
                    "-cp",
                    os.pathsep.join(
                        (
                            str(directory / "classes"),
                            *(
                                str(directory / "lib" / entry["name"])
                                for entry in lock[name]["jars"]
                            ),
                        )
                    ),
                    "at.aau.serg.parsers.MazeMain",
                ),
                identity,
            )
        if name not in {"buf", "oasdiff"}:
            raise ValueError("Unknown analyzer")
        executable = TOOLS / "bin" / name
        if hashlib.sha256(executable.read_bytes()).hexdigest() != installation["identities"][name]:
            raise ValueError("Analyzer checksum changed")
        return ValidatedTool((str(executable),), identity)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ScanError(
            f"Pinned {name} installation unavailable or stale; run make setup-tools."
        ) from exc


# JVM unified logging and VM warnings go to stdout by default; a warning such as a failed thread
# start under load would corrupt the analyzers' JSON results, so both are sent to stderr.
JVM_OUTPUT_TO_STDERR = ("-Xlog:disable", "-Xlog:all=warning:stderr", "-XX:+DisplayVMOutputToStderr")


def tool_command(name: str) -> tuple[str, ...]:
    execution = CURRENT_EXECUTION.get()
    if execution is None:
        return _validated_tool(name).command
    if name not in execution.validated_tools:
        execution.validated_tools[name] = _validated_tool(name)
    return execution.validated_tools[name].command


def verify_tools(execution: Execution) -> None:
    for name, validated in execution.validated_tools.items():
        if _validated_tool(name) != validated:
            raise ScanError(f"Pinned {name} installation changed during ingestion.")


async def run_tool(
    name: str,
    *args: str,
    accepted: tuple[int, ...] = (0,),
    cwd: Path | None = None,
    timeout: float | None = None,
) -> bytes:
    async with analyzer_slot(name):
        returncode, stdout = await capture(
            *tool_command(name),
            *args,
            timeout=TIMEOUT_SECONDS if timeout is None else timeout,
            cwd=cwd,
        )
        if returncode not in accepted:
            raise ScanError(f"{name} failed with exit code {returncode}; analysis is incomplete.")
        if returncode == 100 and not stdout.strip():
            raise ScanError(
                f"{name} failed without structured diagnostics; analysis is incomplete."
            )
        return stdout


async def run_tool_batch(name: str, jobs: tuple[tuple[str, ...], ...]) -> tuple[bytes, ...]:
    """Reuse a JVM within each worker while retaining each job's complete output."""
    if not jobs:
        return ()

    async def run(batch: tuple[tuple[str, ...], ...]) -> tuple[bytes, ...]:
        with tempfile.TemporaryDirectory(prefix=f"maze-{name}-batch-") as temporary:
            request = Path(temporary) / "jobs.json"
            request.write_text(json.dumps(batch))
            payload = await run_tool(
                name,
                "--batch",
                str(request),
                cwd=request.parent,
                timeout=TIMEOUT_SECONDS * len(batch),
            )
        try:
            results = json.loads(payload)
            if (
                not isinstance(results, list)
                or len(results) != len(batch)
                or any(not isinstance(item, dict) for item in results)
            ):
                raise ValueError("Unexpected batch result inventory")
        except ValueError as exc:
            raise ScanError(f"{name} returned an invalid or incomplete batch.") from exc
        return tuple(json.dumps(item).encode() for item in results)

    with execution_scope() as execution:
        workers = min(execution.workers or 1, len(jobs))
        batches = await ordered_map(run, tuple(jobs[i::workers] for i in range(workers)))
    results = [b""] * len(jobs)
    for i, batch in enumerate(batches):
        results[i::workers] = batch
    return tuple(results)


def tool_versions() -> tuple[tuple[str, str], ...]:
    """Identify pinned external tools and the active Python/Semgrep environment."""
    lock = json.loads((ROOT / "toolchain.lock.json").read_text())
    return tuple(
        (name, str(lock[name]["version"]))
        for name in (
            "oasdiff",
            "buf",
            "javaparser",
            "code2dfd",
            "autooas",
        )
    ) + (("semgrep", version("semgrep")), ("python", platform.python_version()))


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
