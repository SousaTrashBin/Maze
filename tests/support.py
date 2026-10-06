"""Shared isolated fixtures; never compile or run the example application."""

import os
import shutil
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
BASELINE = FIXTURES / "openapi/baseline"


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


@contextmanager
def microservices() -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="maze-tests-") as directory:
        target = Path(directory).resolve() / "project"
        shutil.copytree(FIXTURES / "microservices", target)
        yield target
