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
                "declared_media": ["application/json"],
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
                    "grpc_bindings",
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
            for key in ("methods", "response_type", "response_media", "declared_media"):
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
            "declared_media": ["application/json"],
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
            ("declared_media", [False]),
            ("declared_media", "text/html"),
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
            {"declared_media": ()},
            {"declared_media": (False,)},
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                replace(endpoint, **values)

    def test_generated_operation_only_carries_media_from_matching_method(self):
        from orchestrator.core.analysis.cache import ExtractionCache
        from orchestrator.core.application import ContractDocument
        from orchestrator.core.communication.http import RestExtraction
        from orchestrator.core.contracts.generation import GeneratedContract, GenerationInput
        from orchestrator.core.integrations.autooas import AutoOasOperation
        from orchestrator.pipeline.ingestion import _provider_endpoints

        witness = JavaEndpoint(
            "p",
            "Resource.java",
            3,
            ("/",),
            False,
            False,
            methods=("GET",),
            declared_media=("text/html",),
        )
        operation = AutoOasOperation("/", "GET", "Resource.java", 3, "Resource", "get()")
        contract = GeneratedContract(
            "p",
            "spring",
            ContractDocument.from_schema("p", {"paths": {"/": {"get": {}, "post": {}}}}).document,
            (),
            GenerationInput("Resource.java", "a" * 64),
            "source",
            "/",
            "test",
            operations=(operation,),
        )
        cache = ExtractionCache(Path.cwd())
        cache.generated_contracts = (contract,)
        for endpoints, verb, expected in (
            ((witness,), "GET", ("text/html",)),
            ((witness,), "POST", None),
            ((replace(witness, methods=None),), "GET", None),
            ((witness, replace(witness, paths=("/other",))), "GET", None),
        ):
            with self.subTest(verb=verb, endpoints=endpoints):
                cache.rest = RestExtraction((), endpoints=endpoints)
                cache.generated_contracts = (
                    replace(contract, operations=(replace(operation, method=verb),)),
                )
                self.assertEqual(_provider_endpoints(cache)[0].declared_media, expected)
