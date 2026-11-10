"""Console-only lifecycle and preparation guidance; no analyzer or policy state."""

import asyncio
import os
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import TextIO

from rich.status import Status

from orchestrator.core.diagnostics import DiagnosticNotice
from orchestrator.reporting.terminal import TextReporter


@dataclass
class ConsoleSession:
    reporter: TextReporter
    stream: TextIO | None = None
    clock: Callable[[], float] = perf_counter

    @property
    def output(self) -> TextIO:
        return self.stream if self.stream is not None else sys.stdout

    @contextmanager
    def stage(self, name: str) -> Iterator[None]:
        stream = self.output
        interactive = (
            stream.isatty() and not os.environ.get("CI") and os.environ.get("TERM") != "dumb"
        )
        status = (
            Status(
                self.reporter._cell(name, stream),
                console=self.reporter._console(stream),
                spinner="line" if self.reporter._ascii(stream) else "dots",
            )
            if interactive
            else None
        )
        started = self.clock()
        if status is not None:
            status.start()
        else:
            self.reporter._line("Starting: " + name, stream, style="dim")
        outcome = "Completed"
        try:
            yield
        except BaseException as exc:
            outcome = (
                "Cancelled"
                if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt))
                else "Failed"
            )
            raise
        finally:
            if status is not None:
                status.stop()
            self.reporter._line(
                f"{outcome}: {name} · {max(0, self.clock() - started):.1f}s",
                stream,
                style="dim" if outcome == "Completed" else "bold red",
            )

    def notices(self, notices: Sequence[DiagnosticNotice]) -> None:
        self.reporter.render_notices(notices, self.output)

    def reports(self, output: Path, *, logical: bool = True) -> None:
        self.reporter._line("Reports     " + str(output.resolve()), self.output)
        if logical:
            self.reporter._line(
                "Evidence    " + str(output.resolve() / "logical/detailed.txt"),
                self.output,
                style="dim",
            )
            self.reporter._line(
                "Diagnostics " + str(output.resolve() / "logical/debug.txt"),
                self.output,
                style="dim",
            )
