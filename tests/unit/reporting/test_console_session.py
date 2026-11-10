"""Interactive progress is transient; CI gets deterministic lifecycle messages."""

import asyncio
import os
import unittest
from io import StringIO
from unittest.mock import patch

from orchestrator.core.diagnostics import DiagnosticNotice
from orchestrator.reporting.session import ConsoleSession
from orchestrator.reporting.terminal import TextReporter


class ConsoleSessionTests(unittest.TestCase):
    def test_redirected_progress_is_plain_and_reports_real_stage_outcomes(self):
        output = StringIO()
        ticks = iter((1.0, 2.5, 3.0, 4.0))
        session = ConsoleSession(TextReporter(), stream=output, clock=lambda: next(ticks))
        with session.stage("Prepare inputs"):
            pass
        with self.assertRaisesRegex(ValueError, "broken"):
            with session.stage("Analyze"):
                raise ValueError("broken")
        text = output.getvalue()
        self.assertIn("Starting: Prepare inputs", text)
        self.assertIn("Completed: Prepare inputs", text)
        self.assertIn("1.5s", text)
        self.assertIn("Failed: Analyze", text)
        self.assertNotIn("\x1b", text)

    def test_cancellation_is_not_completed_and_is_not_swallowed(self):
        output = StringIO()
        session = ConsoleSession(TextReporter(), stream=output)
        with self.assertRaises(asyncio.CancelledError):
            with session.stage("Prepare"):
                raise asyncio.CancelledError
        self.assertIn("Cancelled: Prepare", output.getvalue())
        self.assertNotIn("Completed: Prepare", output.getvalue())

    def test_tty_status_is_stopped_on_failure_but_ci_never_redraws(self):
        class Terminal(StringIO):
            def isatty(self):
                return True

        output = Terminal()
        session = ConsoleSession(TextReporter(), stream=output)
        with (
            patch.dict(os.environ, {"TERM": "xterm", "CI": ""}),
            patch("orchestrator.reporting.session.Status") as status,
        ):
            with self.assertRaises(ValueError):
                with session.stage("Scan"):
                    raise ValueError("failure")
            status.return_value.start.assert_called_once()
            status.return_value.stop.assert_called_once()
        with (
            patch.dict(os.environ, {"CI": "true"}),
            patch("orchestrator.reporting.session.Status") as status,
        ):
            with session.stage("Scan"):
                pass
            status.assert_not_called()

    def test_notices_consolidate_scopes_and_keep_selections_for_debug(self):
        output = StringIO()
        session = ConsoleSession(TextReporter(), stream=output)
        notices = tuple(
            DiagnosticNotice(
                "prepare.config",
                "Configuration selection unresolved",
                (f"service{i}",),
                "Supply a deployment context.",
            )
            for i in range(7)
        )
        session.notices(
            (*notices, DiagnosticNotice("prepare.selection", "internal selection", debug_only=True))
        )
        text = output.getvalue()
        self.assertEqual(text.count("Configuration selection unresolved"), 1)
        self.assertIn("7 services", text)
        self.assertNotIn("internal selection", text)
        self.assertIn("Supply a deployment context.", text)
