"""Availability requires a validated descriptor and owned source mapping."""

import copy
import json
import unittest
from dataclasses import replace

from orchestrator.core.contracts.buf import BufFacts, ProtoImage, _rpc_methods, compare_buf
from orchestrator.core.tooling.errors import ScanError


class RpcInventoryTests(unittest.TestCase):
    def image(self, document):
        return ProtoImage(
            "p", json.dumps(document), ("shop.Shop",), ("p/shop.proto",), ("shop.proto",)
        )

    def document(self):
        return {
            "file": [
                {
                    "name": "shop.proto",
                    "package": "shop",
                    "service": [{"name": "Shop", "method": [{"name": "Get"}]}],
                }
            ]
        }

    def test_qualified_methods_and_empty_method_inventory(self):
        document = self.document()
        methods = _rpc_methods(self.image(document), "shop.Shop")
        self.assertEqual([m.identity for m in methods], ["shop.Shop/Get"])
        del document["file"][0]["service"][0]["method"]
        self.assertEqual(_rpc_methods(self.image(document), "shop.Shop"), ())

    def test_malformed_and_duplicate_inventories_fail_closed(self):
        for variant in (
            "files",
            "services",
            "methods",
            "duplicate-method",
            "duplicate-service",
            "foreign",
            "duplicate-file",
            "empty-method",
            "wrong-identity",
            "source-map",
        ):
            document = copy.deepcopy(self.document())
            file = document["file"][0]
            service = file["service"][0]
            if variant == "files":
                document["file"] = None
            elif variant == "services":
                file["service"] = None
            elif variant == "methods":
                service["method"] = None
            elif variant == "duplicate-method":
                service["method"].append({"name": "Get"})
            elif variant == "duplicate-service":
                file["service"].append(copy.deepcopy(service))
            elif variant == "foreign":
                file["name"] = "../foreign.proto"
            elif variant == "duplicate-file":
                document["file"].append(copy.deepcopy(file))
            elif variant == "empty-method":
                service["method"][0]["name"] = ""
            image = self.image(document)
            if variant == "wrong-identity":
                image = replace(image, rpc_services=("wrong.Shop",))
            elif variant == "source-map":
                image = replace(image, files=())
            with self.subTest(variant=variant), self.assertRaises(ScanError):
                _rpc_methods(image, "shop.Shop")


class UncomparedRpcInventoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_malformed_unmatched_service_does_not_become_clean_coverage(self):
        image = ProtoImage(
            "p",
            json.dumps({"file": [{"name": "shop.proto", "service": None}]}),
            ("shop.Shop",),
            ("p/shop.proto",),
            ("shop.proto",),
        )
        with self.assertRaises(ScanError):
            await compare_buf(BufFacts(images=(image,)))
