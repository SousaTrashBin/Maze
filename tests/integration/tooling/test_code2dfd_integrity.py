"""The installed fork identity binds source, dependencies, and the archive lock."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.toolchain import ROOT, TOOLS, tool_command


class Code2DFDIntegrityTests(unittest.TestCase):
    def test_changed_installation_and_lock_cannot_run_the_engine(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            tools = root / ".tools"
            tools.mkdir()
            shutil.copyfile(ROOT / "toolchain.lock.json", root / "toolchain.lock.json")
            shutil.copyfile(TOOLS / "installation.json", tools / "installation.json")
            shutil.copytree(TOOLS / "code2dfd", tools / "code2dfd", symlinks=True)
            with (
                patch("orchestrator.core.tooling.toolchain.ROOT", root),
                patch("orchestrator.core.tooling.toolchain.TOOLS", tools),
            ):
                command = tool_command("code2dfd")
                for relative in ("maze_headless.py", "core/dfd_extraction.py", ".venv/pyvenv.cfg"):
                    with self.subTest(relative=relative):
                        path = tools / "code2dfd" / relative
                        original = path.read_bytes()
                        path.write_bytes(original + b"\nchanged installation\n")
                        with self.assertRaises(ScanError):
                            tool_command("code2dfd")
                        path.write_bytes(original)
                        self.assertEqual(tool_command("code2dfd"), command)
                lock = root / "toolchain.lock.json"
                lock.write_text(lock.read_text() + " ")
                with self.assertRaises(ScanError):
                    tool_command("code2dfd")
