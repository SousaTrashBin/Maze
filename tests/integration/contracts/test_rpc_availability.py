"""Real descriptors distinguish method availability from encoding compatibility."""

import json
import unittest
from dataclasses import replace

from orchestrator.core.contracts.buf import compare_buf, extract_buf
from orchestrator.core.results import Severity
from orchestrator.core.tooling.errors import ScanError
from tests.support.applications import microservices

PROTO = """syntax = "proto3";
package shop;
message Request {}
message Reply {}
service Shop {
  rpc Kept(Request) returns (Reply);
  rpc Removed(Request) returns (Reply);
  rpc Other(Request) returns (Reply);
}
"""


class RpcAvailabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_method_and_payload_changes_remain_distinct_findings(self):
        with microservices() as target:
            path = target / "orders/shop.proto"
            source = PROTO.replace("message Reply {}", "message Reply { string value=1; }")
            path.write_text(source)
            before = await extract_buf(target)
            path.write_text(
                source.replace("  rpc Removed(Request) returns (Reply);\n", "").replace(
                    "string value=1;", "bool value=1;"
                )
            )
            after = await extract_buf(target)
            findings, _, count = await compare_buf(replace(after, baseline_images=before.images))
            self.assertEqual(count, 1)
            self.assertEqual(len(findings), 2)
            self.assertTrue(all(f.severity is Severity.ERROR for f in findings))
            self.assertEqual(
                {f.rule_id for f in findings},
                {"maze:grpc-method-retained", "maze:buf-field-wire-json-compatible-type"},
            )

    async def test_unmatched_invalid_descriptor_cannot_be_accepted(self):
        with microservices() as target:
            (target / "orders/shop.proto").write_text(PROTO)
            facts = await extract_buf(target)
            for variant in ("method", "package", "input", "syntax"):
                descriptor = json.loads(facts.images[0].document)
                file = descriptor["file"][0]
                rpc_services = facts.images[0].rpc_services
                if variant == "method":
                    file["service"][0]["method"][0]["name"] = "Get/Other"
                elif variant == "package":
                    file["package"] = "shop/invalid"
                    rpc_services = ("shop/invalid.Shop",)
                elif variant == "input":
                    file["service"][0]["method"][0]["inputType"] = None
                else:
                    file["syntax"] = "bogus"
                image = replace(
                    facts.images[0], document=json.dumps(descriptor), rpc_services=rpc_services
                )
                with self.subTest(variant=variant), self.assertRaises(ScanError):
                    await compare_buf(replace(facts, images=(image,)))

    async def test_method_removal_location_is_the_retained_rpc_service_file(self):
        with microservices() as target:
            (target / "orders/a_payload.proto").write_text(
                'syntax="proto3"; package shop; message Request {} message Reply {}'
            )
            path = target / "orders/z_shop.proto"
            source = """syntax="proto3"; package shop; import "a_payload.proto";
service Shop { rpc Gone(Request) returns(Reply); }
"""
            path.write_text(source)
            before = await extract_buf(target)
            path.write_text(source.replace("rpc Gone(Request) returns(Reply);", ""))
            after = await extract_buf(target)
            findings, _, _ = await compare_buf(replace(after, baseline_images=before.images))
            removed = next(f for f in findings if f.rule_id == "maze:grpc-method-retained")
            self.assertEqual(removed.file, "orders/z_shop.proto")
            self.assertEqual(removed.line_number, 0)

    async def test_baseline_method_removal_is_an_error(self):
        with microservices() as target:
            path = target / "orders/shop.proto"
            path.write_text(PROTO)
            before = await extract_buf(target)
            path.write_text(PROTO.replace("  rpc Removed(Request) returns (Reply);\n", ""))
            after = await extract_buf(target)
            findings, _, count = await compare_buf(replace(after, baseline_images=before.images))
            removed = [f for f in findings if f.rule_id == "maze:grpc-method-retained"]
            self.assertEqual(count, 1)
            self.assertEqual(len(removed), 1)
            self.assertIs(removed[0].severity, Severity.ERROR)
            self.assertIn("shop.Shop/Removed", removed[0].issue)
            self.assertTrue(any("invocation" in detail for detail in removed[0].details))

    async def test_replica_difference_is_a_warning(self):
        with microservices() as target:
            (target / "orders/shop.proto").write_text(PROTO)
            (target / "payments/shop.proto").write_text(
                PROTO.replace("  rpc Removed(Request) returns (Reply);\n", "")
            )
            findings, _, count = await compare_buf(await extract_buf(target))
            removed = [f for f in findings if f.rule_id == "maze:grpc-method-retained"]
            self.assertEqual(count, 1)
            self.assertEqual(len(removed), 1)
            self.assertIs(removed[0].severity, Severity.WARNING)

    async def test_adding_a_method_preserves_baseline_method_availability(self):
        with microservices() as target:
            path = target / "orders/shop.proto"
            path.write_text(PROTO.replace("  rpc Removed(Request) returns (Reply);\n", ""))
            before = await extract_buf(target)
            path.write_text(PROTO)
            after = await extract_buf(target)
            findings, _, count = await compare_buf(replace(after, baseline_images=before.images))
            self.assertEqual(count, 1)
            self.assertFalse([f for f in findings if f.rule_id == "maze:grpc-method-retained"])

    async def test_removed_methods_have_distinct_investigation_identities(self):
        with microservices() as target:
            path = target / "orders/shop.proto"
            path.write_text(PROTO)
            before = await extract_buf(target)
            path.write_text(
                PROTO.replace("  rpc Removed(Request) returns (Reply);\n", "").replace(
                    "  rpc Other(Request) returns (Reply);\n", ""
                )
            )
            after = await extract_buf(target)
            findings, _, _ = await compare_buf(replace(after, baseline_images=before.images))
            removed = [f for f in findings if f.rule_id == "maze:grpc-method-retained"]
            self.assertEqual(len(removed), 2)
            self.assertEqual(len({f.presentation.identity for f in removed if f.presentation}), 2)
