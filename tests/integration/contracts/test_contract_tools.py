"""Real pinned analyzers run against isolated source; target code never executes."""

import json
import unittest
from dataclasses import replace

from orchestrator.core.contracts.buf import compare_buf, extract_buf
from orchestrator.core.discovery.services import discover_services
from orchestrator.core.java.extraction import extract_java
from orchestrator.core.results import AnalysisReport, Severity, ValidationResult
from orchestrator.core.tooling.errors import ScanError
from orchestrator.logical_analysis.contracts.rest_compatibility import (
    RestCompatibilityValidator,
)
from orchestrator.reporting.grouping import issue_groups
from tests.support.applications import microservices
from tests.support.ingestion import captured_model


class ContractToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_java_parser_extracts_records_and_dto_response_mismatch(self):
        with microservices() as target:
            directory = target / "orders/src/main/java"
            (directory / "client").mkdir()
            (directory / "client/Item.java").write_text(
                "package client; public record Item(String count) {}"
            )
            (directory / "Danger.java").write_text(
                'class Danger { static { throw new RuntimeException("must not execute"); } }'
            )
            (directory / "Client.java").write_text(
                '@org.springframework.cloud.openfeign.FeignClient(name="payments") interface Client { @GetMapping("/items") client.Item item(); }'
            )
            spec = {
                "openapi": "3.0.3",
                "info": {"title": "Items", "version": "1"},
                "paths": {
                    "/items": {
                        "get": {
                            "responses": {
                                "200": {
                                    "description": "OK",
                                    "content": {
                                        "application/json": {
                                            "schema": {
                                                "type": "object",
                                                "properties": {"count": {"type": "integer"}},
                                            }
                                        }
                                    },
                                }
                            }
                        }
                    }
                },
            }
            (target / "payments/openapi.json").write_text(json.dumps(spec))
            facts = await extract_java(target, discover_services(target))
            item = next(dto for dto in facts.dtos if dto.name == "client.Item")
            self.assertEqual(item.fields[0].type, "java.lang.String")
            result = await RestCompatibilityValidator().validate(await captured_model(target))
            self.assertTrue(
                any("response field count" in violation.issue for violation in result.violations)
            )
            self.assertTrue(any("nullability" in issue.detail for issue in result.coverage))
            self.assertEqual(list(target.rglob("*.class")), [])
            # A different imported Item must not bind to the one known local DTO.
            (directory / "Client.java").write_text(
                'import elsewhere.Item; @org.springframework.cloud.openfeign.FeignClient(name="payments") interface Client { @GetMapping("/items") Item item(); }'
            )
            unresolved = await RestCompatibilityValidator().validate(await captured_model(target))
            self.assertFalse(
                any(
                    "response field count" in violation.issue for violation in unresolved.violations
                )
            )
            self.assertTrue(
                any("missing or ambiguous" in issue.detail for issue in unresolved.coverage)
            )

    async def test_buf_handles_imports_nested_messages_oneof_and_streaming(self):
        with microservices() as target:
            payload = 'syntax="proto3"; package shop; message Reply { message Meta { string label=1; } oneof value { string text=1; int32 count=2; } Meta meta=3; } message Request {}'
            rpc = 'syntax="proto3"; package shop; import "payload.proto"; service Shop { rpc Get(Request) returns (Reply); rpc List(Request) returns (Reply); }'
            for name in ("orders", "payments"):
                directory = target / name / "src/main/proto"
                directory.mkdir(parents=True)
                (directory / "payload.proto").write_text(payload)
                (directory / "shop.proto").write_text(rpc)
                # Target Buf configuration must not trigger remote dependency resolution.
                (target / name / "buf.yaml").write_text(
                    "version: v2\ndeps: [buf.build/invalid/must-not-contact]\n"
                )
            facts = await extract_buf(target)
            clean, coverage, count = await compare_buf(facts)
            self.assertEqual(clean, ())
            self.assertEqual(coverage, ())
            self.assertEqual(count, 1)
            path = target / "payments/src/main/proto/shop.proto"
            path.write_text(rpc.replace("returns (Reply)", "returns (stream Reply)"))
            changed = await extract_buf(target)
            findings, _, _ = await compare_buf(changed)
            self.assertTrue(any("stream" in finding.issue.lower() for finding in findings))
            self.assertTrue(all(finding.file.endswith("shop.proto") for finding in findings))
            self.assertTrue(all(finding.severity is Severity.WARNING for finding in findings))
            self.assertEqual(len(findings), 4)  # two operations, both directions
            self.assertEqual(
                len(
                    issue_groups(
                        AnalysisReport(
                            (ValidationResult(validator_name="gRPC", violations=findings),)
                        )
                    )
                ),
                4,
            )
            for finding in findings:
                self.assertTrue(
                    finding.issue.startswith(
                        "gRPC replica contract disagreement; client/server roles unresolved:"
                    )
                )
                self.assertTrue(finding.rule_id.startswith("maze:buf-"))
                self.assertTrue(finding.tool_message)
                self.assertEqual(finding.to_dict()["issue"], finding.issue)
                self.assertIn("RPC service: shop.Shop", finding.details)
                self.assertIsNotNone(finding.presentation)
                assert finding.presentation is not None
                self.assertIsNone(
                    finding.presentation.identity
                )  # streaming RPC rows lack method identity
            self.assertEqual(list(target.rglob("*.class")), [])

    async def test_buf_baseline_additions_are_directional_and_unrelated_types_are_ignored(self):
        with microservices() as target:
            proto = 'syntax="proto3"; package shop; message Request {} message Reply { string name=1; } message Unused { string old=1; } service Shop { rpc Get(Request) returns(Reply); }'
            path = target / "orders/shop.proto"
            path.write_text(proto)
            before = await extract_buf(target)
            path.write_text(
                proto.replace("string name=1;", "string name=1; int32 count=2;").replace(
                    "string old=1;", "bool old=1;"
                )
            )
            after = await extract_buf(target)
            findings, _, count = await compare_buf(replace(after, baseline_images=before.images))
            self.assertEqual(findings, ())
            self.assertEqual(count, 1)
            path.write_text(proto.replace("string name=1;", "bool name=1;"))
            breaking = await extract_buf(target)
            findings, _, _ = await compare_buf(replace(breaking, baseline_images=before.images))
            self.assertTrue(findings)
            self.assertTrue(all(finding.severity is Severity.ERROR for finding in findings))
            path.write_text(proto.replace("service Shop { rpc Get(Request) returns(Reply); }", ""))
            removed = await extract_buf(target)
            findings, _, _ = await compare_buf(replace(removed, baseline_images=before.images))
            self.assertTrue(findings)
            self.assertTrue(all(finding.severity is Severity.ERROR for finding in findings))

    async def test_buf_unresolved_import_fails_instead_of_passing(self):
        with microservices() as target:
            (target / "orders/shop.proto").write_text('syntax="proto3"; import "missing.proto";')
            with self.assertRaises(ScanError):
                await extract_buf(target)
