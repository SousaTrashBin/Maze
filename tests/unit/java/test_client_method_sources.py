"""Inherited method origins must remain inside the client's owned source inputs."""

import tempfile
import unittest
from pathlib import Path

from orchestrator.core.discovery.services import Service
from orchestrator.core.java.protocol import _decode_capabilities
from orchestrator.core.tooling.errors import ScanError


class ClientMethodSourceTests(unittest.TestCase):
    def test_outside_and_foreign_method_origins_cannot_establish_operations(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary).resolve()
            root = parent / "project"
            for name in ("orders", "payments"):
                (root / name).mkdir(parents=True)
            (root / "orders/Client.java").write_text("interface Client {}")
            (root / "payments/Base.java").write_text("interface Base {}")
            (parent / "Outside.java").write_text("interface Outside {}")
            services = (Service("orders", "orders"), Service("payments", "payments"))
            method = {
                "file": "../payments/Base.java",
                "first": 1,
                "last": 1,
                "column": 1,
                "name": "items",
                "annotations": [],
                "parameters": "",
                "return_type": "String",
            }
            data = {
                "clients": [
                    {
                        "file": "Client.java",
                        "line": 1,
                        "annotations": [],
                        "qualified_name": "Client",
                        "inherited": True,
                        "methods": [method],
                    }
                ],
                "coverage": [],
                "customizations": [],
            }
            clients, methods, coverage, _ = _decode_capabilities(
                data, root, root / "orders", services[0], services
            )
            self.assertEqual(clients[0].methods, ())
            self.assertEqual(methods, ())
            self.assertIn("outside its service-owned", coverage[0].detail)
            for value in (str(parent / "Outside.java"), "absent.java"):
                with self.subTest(file=value):
                    method["file"] = value
                    with self.assertRaises(ScanError):
                        _decode_capabilities(data, root, root / "orders", services[0], services)
