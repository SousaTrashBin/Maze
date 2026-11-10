"""Source-size inventory rejects forged, partial and inconsistent wire values."""

import tempfile
import unittest
from pathlib import Path

from orchestrator.core.discovery.services import Service
from orchestrator.core.java.protocol import _decode_source_sizes
from orchestrator.core.tooling.errors import ScanError


class SourceSizeProtocolTests(unittest.TestCase):
    def test_malformed_counts_and_source_paths_fail_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "App.java").write_text("class App {}\n")
            service = Service("app", ".")
            row = {"file": "App.java", "code_lines": 1, "status": "measured"}

            def decode(rows):
                return _decode_source_sizes({"source_sizes": rows}, root, root, service, (service,))

            self.assertEqual(decode([row])[0].code_lines, 1)
            for key, value in (
                ("file", "../App.java"),
                ("file", str(root / "App.java")),
                ("code_lines", True),
                ("code_lines", -1),
                ("code_lines", 100),
                ("code_lines", None),
                ("status", []),
                ("status", "generated"),
            ):
                with self.subTest(key=key, value=value), self.assertRaises(ScanError):
                    decode([row | {key: value}])
            for rows in (None, [row, row]):
                with self.assertRaises(ScanError):
                    decode(rows)
