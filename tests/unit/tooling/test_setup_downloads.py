"""Cached analyzer bytes must still match the committed checksums."""

import hashlib
import tempfile
import unittest
from pathlib import Path

from scripts.setup_tools import download


class SetupDownloadTests(unittest.TestCase):
    def test_cache_hit_and_corrupt_entry_replacement(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "analyzer.jar"
            source.write_bytes(b"pinned analyzer")
            entry = {
                "url": source.as_uri(),
                "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            }
            cache = root / "downloads"
            self.assertEqual(download(entry, cache), b"pinned analyzer")
            source.unlink()
            self.assertEqual(download(entry, cache), b"pinned analyzer")
            (cache / entry["sha256"]).write_bytes(b"corrupt")
            source.write_bytes(b"pinned analyzer")
            self.assertEqual(download(entry, cache), b"pinned analyzer")
            self.assertEqual((cache / entry["sha256"]).read_bytes(), b"pinned analyzer")
            self.assertEqual(len(list(cache.iterdir())), 1)

    def test_bad_replacement_is_not_cached(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "analyzer.jar"
            source.write_bytes(b"unexpected")
            cache = root / "downloads"
            cache.mkdir()
            entry = {"url": source.as_uri(), "sha256": hashlib.sha256(b"expected").hexdigest()}
            (cache / entry["sha256"]).write_bytes(b"corrupt")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                download(entry, cache)
            self.assertEqual(list(cache.iterdir()), [])


class SourcePatchTests(unittest.TestCase):
    def test_pinned_source_patch_is_repeatable_and_rejects_mismatches(self):
        import json
        from unittest.mock import patch

        from scripts.setup_tools import patch_source

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "installed/core.py"
            source.parent.mkdir()
            source.write_text("before\n")
            payload = json.dumps(
                {
                    "file": "core.py",
                    "before_sha256": hashlib.sha256(b"before\n").hexdigest(),
                    "after_sha256": hashlib.sha256(b"after\n").hexdigest(),
                    "original": "before",
                    "replacement": "after",
                }
            ).encode()
            (root / "patch.json").write_bytes(payload)
            entry = {"path": "patch.json", "sha256": hashlib.sha256(payload).hexdigest()}
            with patch("scripts.setup_tools.ROOT", root):
                patch_source(source.parent, entry)
                self.assertEqual(source.read_text(), "after\n")
                patch_source(source.parent, entry)
                self.assertEqual(source.read_text(), "after\n")
                source.write_text("unexpected source\n")
                with self.assertRaisesRegex(ValueError, "source checksum"):
                    patch_source(source.parent, entry)
                self.assertEqual(source.read_text(), "unexpected source\n")
                (root / "patch.json").write_bytes(payload + b" ")
                with self.assertRaisesRegex(ValueError, "patch checksum"):
                    patch_source(source.parent, entry)
