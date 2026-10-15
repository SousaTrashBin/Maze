"""Analyzer process environment for isolated tests."""

import os
import shutil
import sys
from pathlib import Path


def tool_environment() -> dict[str, str]:
    """Find tools beside the running Python as well as on the caller's PATH."""
    env = os.environ.copy()
    env["PATH"] = os.pathsep.join((str(Path(sys.executable).parent), env.get("PATH", "")))
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["SEMGREP_SEND_METRICS"] = "off"
    return env


def require_semgrep() -> None:
    if shutil.which("semgrep", path=tool_environment()["PATH"]) is None:
        raise RuntimeError(
            "Integration/E2E tests require Semgrep. Run `uv sync --group dev` first."
        )
