"""Unknown endpoint declarations cannot become qualified source witnesses."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from orchestrator.core.discovery.services import Service
from orchestrator.core.java.models import JavaEndpoint
from orchestrator.core.java.protocol import decode_java
from orchestrator.core.java.serialization import SerializerKind
from orchestrator.core.tooling.errors import ScanError


class ProviderEndpointTests(unittest.TestCase):
    def test_native_boundary_rejects_missing_malformed_and_foreign_facts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "Resource.java").write_text("class Resource {}")
            service = Service("p", ".")
            row = {
                "file": "Resource.java",
                "line": 1,
                "paths": ["/items"],
                "versioned": False,
                "uncertain": False,
                "methods": ["GET"],
                "response_type": "java.lang.String",
                "response_media": ["application/json"],
                "origin": "direct_source",
                "witnesses": [],
                "conditions": [],
            }
            data = {
                key: []
                for key in (
                    "dtos",
                    "responses",
                    "http_calls",
                    "grpc_calls",
                    "source_sizes",
                    "clients",
                    "coverage",
                    "customizations",
                    "controllers",
                    "endpoints",
                    "loops",
                    "payloads",
                    "requests",
                    "messages",
                    "source_methods",
                )
            }
            for key in ("methods", "response_type", "response_media"):
                bad = {k: v for k, v in row.items() if k != key}
                with self.subTest(missing=key), self.assertRaises(ScanError):
                    decode_java(
                        data | {"endpoints": [bad]},
                        root,
                        root,
                        service,
                        (service,),
                        SerializerKind.JACKSON,
                        (),
                    )
            for key, value in (
                ("methods", ["get"]),
                ("response_media", "application/json"),
                ("file", "../foreign.java"),
                ("response_type", True),
            ):
                with self.subTest(key=key), self.assertRaises(ScanError):
                    decode_java(
                        data | {"endpoints": [row | {key: value}]},
                        root,
                        root,
                        service,
                        (service,),
                        SerializerKind.JACKSON,
                        (),
                    )

    def test_portable_boundary_requires_exact_fields_and_lists(self):
        row = {
            "service": "p",
            "file": "p/Resource.java",
            "line": 3,
            "paths": ["/items"],
            "versioned": False,
            "uncertain": False,
            "methods": ["GET"],
            "response_type": "java.lang.String",
            "response_media": ["application/json"],
            "origin": "direct_source",
            "witnesses": [],
            "conditions": [],
        }
        self.assertEqual(JavaEndpoint.parse(row).methods, ("GET",))
        for key in row:
            with self.subTest(missing=key), self.assertRaises(ValueError):
                JavaEndpoint.parse({k: v for k, v in row.items() if k != key})
        for key, value in (
            ("methods", "GET"),
            ("response_media", "application/json"),
            ("paths", "/items"),
            ("line", True),
            ("methods", [["GET"]]),
            ("response_media", [False]),
        ):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                JavaEndpoint.parse(row | {key: value})

    def test_unknown_defaults_and_qualified_values(self):
        endpoint = JavaEndpoint("p", "p/Resource.java", 3, ("/items",), False, False)
        self.assertIsNone(endpoint.methods)
        self.assertIsNone(endpoint.response_type)
        self.assertIsNone(endpoint.response_media)
        qualified = replace(
            endpoint,
            methods=("GET",),
            response_type="java.lang.String",
            response_media=("application/json",),
        )
        self.assertEqual(qualified.methods, ("GET",))

    def test_invalid_qualified_fields_are_rejected(self):
        endpoint = JavaEndpoint("p", "p/Resource.java", 3, ("/items",), False, False)
        for values in (
            {"methods": ()},
            {"methods": ("get",)},
            {"methods": ("GET", "GET")},
            {"response_type": ""},
            {"response_type": True},
            {"response_media": ()},
            {"response_media": (False,)},
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                replace(endpoint, **values)
