"""A captured input is stable and never rereads the original checkout."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.capture import capture


class CaptureTests(unittest.TestCase):
    def test_contents_are_read_once_and_materialization_is_independent(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve() / "source"
            root.mkdir()
            source = root / "application.properties"
            source.write_text("public.setting=original\n")
            (root / "target").mkdir()
            (root / "target/Generated.java").write_text("generated input must be ignored")
            original = Path.read_bytes
            reads = []

            def read(path):
                reads.append(path)
                return original(path)

            with patch.object(Path, "read_bytes", read):
                captured = capture(root)
            self.assertEqual(reads, [source])
            source.write_text("public.setting=changed\n")
            destination = Path(temporary) / "captured"
            captured.materialize(destination)
            self.assertEqual(captured.text["application.properties"], "public.setting=original\n")
            self.assertEqual((destination / source.name).read_text(), captured.text[source.name])
            self.assertNotEqual(capture(root).fingerprint, captured.fingerprint)
            with self.assertRaises(TypeError):
                captured.files["new"] = b"mutation"

    def test_detected_capture_mutation_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            source = root / "application.properties"
            source.write_text("before\n")
            original = Path.read_bytes

            def changing_read(path):
                content = original(path)
                path.write_text("after\n")
                return content

            with patch.object(Path, "read_bytes", changing_read):
                with self.assertRaisesRegex(ValueError, "changed while capturing"):
                    capture(root)

    def test_symbolic_link_is_rejected_before_reading(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "application.properties").symlink_to(root / "outside")
            with self.assertRaisesRegex(ValueError, "Symbolic links"):
                capture(root)
