"""Default URI-handler proof cannot be fabricated by malformed helper output."""

import tempfile
import unittest
from pathlib import Path

from orchestrator.core.discovery.services import Service
from orchestrator.core.java.protocol import _decode_http_calls
from orchestrator.core.tooling.errors import ScanError


class HttpCallProtocolTests(unittest.TestCase):
    def test_default_handler_requires_boolean_and_supported_receiver(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "Client.java").write_text("class Client {}")
            service = Service("caller", ".")
            row = {
                "file": "Client.java",
                "line": 1,
                "column": 1,
                "name": "getForObject",
                "receiver": "supported",
                "arguments": ['"http://peer/{id}"', "String.class", '"blue"'],
                "destination": "http://peer/{id}",
                "method": None,
                "destinations": [],
                "default_uri_handler": True,
            }

            def decode(value):
                return _decode_http_calls({"http_calls": [value]}, root, root, service, (service,))

            self.assertTrue(decode(row)[0].default_uri_handler)
            missing = {k: v for k, v in row.items() if k != "default_uri_handler"}
            for invalid in (
                missing,
                row | {"default_uri_handler": 1},
                row | {"receiver": "unknown"},
            ):
                with self.subTest(invalid=invalid), self.assertRaises(ScanError):
                    decode(invalid)
