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
