"""gRPC protocol provenance fails closed before model facts are trusted."""

import tempfile
import unittest
from pathlib import Path

from orchestrator.core.contracts.protobuf import parse_proto
from orchestrator.core.discovery.services import Service
from orchestrator.core.java.protocol import _decode_grpc_bindings, _decode_grpc_calls
from orchestrator.core.tooling.errors import ScanError


class GrpcProtocolTests(unittest.TestCase):
    def test_invalid_source_identity_and_protocol_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "Client.java").write_text("stub.getItem(null);\n")
            service = Service("client", ".")
            row = {
                "file": "Client.java",
                "line": 1,
                "column": 6,
                "name": "getItem",
                "kind": "rpc",
                "service_type": "wire.ShopGrpc",
                "deadline_line": None,
            }

            def decode(rows):
                return _decode_grpc_calls({"grpc_calls": rows}, root, root, service, (service,))

            self.assertEqual(decode([row])[0].name, "getItem")
            for key, value in (
                ("file", "../Client.java"),
                ("file", str(root / "Client.java")),
                ("line", True),
                ("line", 2),
                ("column", 1),
                ("name", "other"),
                ("kind", []),
                ("kind", "http"),
                ("kind", "channel"),
                ("kind", "stub"),
                ("name", "get"),
                ("service_type", ""),
                ("service_type", "wire.Other"),
                ("deadline_line", True),
                ("deadline_line", 2),
            ):
                with self.subTest(key=key, value=value), self.assertRaises(ScanError):
                    decode([row | {key: value}])
            with self.assertRaises(ScanError):
                decode([row, row])
            with self.assertRaises(ScanError):
                decode(None)

    def test_binding_requires_owned_role_and_matching_call_provenance(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "Client.java").write_text("Shop shop;\nshop.used(null);\n")
            service = Service("client", ".")
            call = dict(
                file="Client.java",
                line=2,
                column=6,
                name="used",
                kind="rpc",
                service_type="wire.Shop",
                deadline_line=None,
            )
            row = dict(
                file="Client.java",
                line=1,
                column=6,
                name="shop",
                role="client",
                service_type="wire.Shop",
                client_name="shop",
                calls=[call],
                limits=[],
            )

            def decode(rows):
                return _decode_grpc_bindings(
                    {"grpc_bindings": rows}, root, root, service, (service,)
                )

            self.assertEqual(decode([row])[0].calls[0].name, "used")
            for invalid in (
                row | {"role": "provider"},
                row | {"file": "../Client.java"},
                row | {"column": 5},
                row | {"calls": [call | {"service_type": "wire.Other"}]},
                row | {"calls": [call | {"deadline_line": 1}]},
            ):
                with self.subTest(invalid=invalid), self.assertRaises(ScanError):
                    decode([invalid])
            with self.assertRaises(ScanError):
                decode([row, row])

    def test_local_proto_java_namespace_and_empty_rpc_body_remain_bounded(self):
        text = (
            'syntax="proto3";package schema;option java_package="wire";'
            "message Item{}service Shop{rpc GetItem(Item)returns(Item){}}"
        )
        contract = parse_proto(Path("shop.proto"), "shop.proto", "", text=text).contract
        self.assertIsNotNone(contract)
        assert contract is not None
        self.assertEqual(contract.java_package, "wire")
        for unsupported in (
            text.replace(
                'java_package="wire";', 'java_package="wire";option java_package="other";'
            ),
            text.replace('java_package="wire"', 'java_package="${SECRET}"'),
            text.replace("returns(Item){}", "returns(Item){option custom=true;}"),
        ):
            self.assertIsNone(
                parse_proto(Path("shop.proto"), "shop.proto", "", text=unsupported).contract
            )
