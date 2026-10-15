"""Real Buf, oasdiff and source fixtures verify report metadata and policy isolation."""

import json
import os
import shutil
import unittest
from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from rich.text import Text

from orchestrator.core.analysis.cache import ExtractionCache, extraction_scope
from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.results import AnalysisReport
from orchestrator.logical_analysis.contracts.buf_compatibility import (
    BufCompatibilityValidator,
)
from orchestrator.logical_analysis.contracts.openapi_diff import OpenApiDiffValidator
from orchestrator.logical_analysis.contracts.rest_compatibility import (
    RestCompatibilityValidator,
)
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.models import Pillar
from orchestrator.pipeline.policy import DecisionPolicy
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from orchestrator.pipeline.reporting import write_pillar
from orchestrator.reporting.grouping import ReportView, issue_groups
from orchestrator.reporting.markdown import MarkdownReporter
from orchestrator.reporting.terminal import TextReporter
from tests.support.applications import microservices
from tests.support.environment import tool_environment
from tests.support.paths import BASELINE, FIXTURES


class ReportViewIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_openapi_removal_overview_keeps_contract_sides_without_repeated_extras(self):
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            contract = target / "orders/src/main/resources/openapi.yaml"
            contract.write_text(
                "openapi: 3.0.3\ninfo: {title: Orders, version: 1.0.0}\npaths: {}\n"
            )
            with extraction_scope(ExtractionCache(target, extraction_mode=ExtractionMode.NATIVE)):
                result = await OpenApiDiffValidator(BASELINE).validate(target)
            original = result.to_dict()
            analysis = AnalysisReport((result,))
            self.assertEqual(len(result.violations), 1)
            self.assertEqual(len(issue_groups(analysis)), 1)
            self.assertEqual(analysis.exit_code, 1)
            self.assertEqual(analysis.error_count, 1)
            for view in ReportView:
                output = StringIO()
                TextReporter(view=view, width=160).render(analysis, stream=output)
                markdown = MarkdownReporter().render(analysis, view)
                for rendered in (output.getvalue(), markdown):
                    self.assertIn("updated API contract removes POST /api/v1/orders.", rendered)
                    self.assertIn("maze:oasdiff-api-path-removed-without-deprecation", rendered)
                    if view is ReportView.OVERVIEW:
                        self.assertNotIn("OpenAPI compatibility:", rendered)
                        self.assertNotIn("extra:", rendered)
                        self.assertIn("Before:", rendered)
                        self.assertIn("After:", rendered)
                    else:
                        self.assertIn(
                            "OpenAPI compatibility: api path removed without deprecation", rendered
                        )
                        self.assertIn("Service:", rendered)
                        self.assertIn("Baseline contracts:", rendered)
                    self.assertIn("orders/openapi.yaml", rendered)
                    self.assertIn("orders/src/main/resources/openapi.yaml", rendered)
            self.assertEqual(result.to_dict(), original)
            self.assertEqual(
                result.violations[0].tool_message, "api path removed without deprecation"
            )

    async def test_buf_overview_highlights_reported_values_and_keeps_full_diagnostics(self):
        with TemporaryDirectory(prefix="maze-review-") as temporary:
            target = Path(temporary) / "project"
            shutil.copytree(FIXTURES / "labeled/grpc-broken", target)
            result = await BufCompatibilityValidator().validate(target)
            analysis = AnalysisReport((result,))
            original = result.to_dict()
            self.assertEqual(len(result.violations), 2)
            self.assertEqual(len(issue_groups(analysis)), 2)  # Preserve replica directions.
            self.assertEqual(analysis.exit_code, 0)
            self.assertEqual(analysis.warning_count, 2)
            with patch.dict(os.environ):
                os.environ.pop("NO_COLOR", None)
                for view in ReportView:
                    output = StringIO()
                    TextReporter(use_color=True, width=160, view=view).render(
                        analysis, stream=output
                    )
                    styled = Text.from_ansi(output.getvalue())
                    self.assertIn("producer/shop.proto", styled.plain)
                    self.assertIn("consumer/shop.proto", styled.plain)
                    for value in ("count", "Reply", "string", "int32"):
                        start = styled.plain.index('"' + value + '"') + 1
                        self.assertTrue(
                            any(
                                span.start <= start
                                and span.end >= start + len(value)
                                and span.style.bold
                                and span.style.color.number == 9
                                for span in styled.spans
                            ),
                            value,
                        )
                    markdown = MarkdownReporter().render(analysis, view)
                    self.assertIn('"**string**"', markdown)
                    self.assertIn('"**int32**"', markdown)
                    if view is ReportView.OVERVIEW:
                        self.assertNotIn("developers.google.com", styled.plain)
                        self.assertNotIn("developers.google.com", markdown)
                        self.assertNotIn("extra:", styled.plain)
                        self.assertNotIn("extra:", markdown)
                        self.assertNotIn("Compared contracts:", styled.plain)
                    else:
                        self.assertIn("developers.google.com", styled.plain)
                        self.assertIn("developers.google.com", markdown)
                        self.assertIn("RPC service: shop.Shop", styled.plain)
                        self.assertIn("Roles:", styled.plain)
            self.assertEqual(result.to_dict(), original)
            for finding in result.violations:
                self.assertIn("developers.google.com", finding.issue)
                self.assertIn("developers.google.com", finding.tool_message)
                self.assertEqual(finding.line_number, 4)
                self.assertTrue(finding.presentation.sources)
                self.assertIn("message Reply", finding.presentation.sources[0].content)
            output = StringIO()
            with patch.dict(os.environ, {"NO_COLOR": "1"}):
                TextReporter(use_color=True).render(analysis, stream=output)
            self.assertNotIn("\x1b[", output.getvalue())
            self.assertIn('"int32"', output.getvalue())

    async def test_scalar_response_overview_names_both_types_without_repeated_context(self):
        with TemporaryDirectory(prefix="maze-review-") as temporary:
            target = Path(temporary) / "project"
            shutil.copytree(FIXTURES / "labeled/cross-service/quarkus-rest-mixed-response", target)
            with patch.dict(os.environ, tool_environment()):
                result = await RestCompatibilityValidator().validate(target)
            self.assertEqual(len(result.violations), 1)
            finding = result.violations[0]
            self.assertEqual(
                finding.issue,
                "producer success response 202 (application/json) schema is incompatible with consumer java.lang.Integer.",
            )
            original = finding.to_dict()
            observation = "HTTP 202 (application/json): producer declares object; consumer expects java.lang.Integer."
            analysis = AnalysisReport((result,))
            with patch.dict(os.environ):
                os.environ.pop("NO_COLOR", None)
                for view in ReportView:
                    output = StringIO()
                    TextReporter(use_color=True, width=160, view=view).render(
                        analysis, stream=output
                    )
                    styled = Text.from_ansi(output.getvalue())
                    self.assertIn(observation, styled.plain)
                    self.assertIn(
                        '5 │ interface Client { @GET @Path("/items?filter=") Integer fetch(); }',
                        styled.plain,
                    )
                    self.assertIn("producer/openapi.json", styled.plain)
                    for value in ("object", "java.lang.Integer"):
                        start = styled.plain.index(value)
                        self.assertTrue(
                            any(
                                span.start <= start
                                and span.end >= start + len(value)
                                and span.style.bold
                                and span.style.color.number == 9
                                for span in styled.spans
                            ),
                            value,
                        )
                    markdown = MarkdownReporter().render(analysis, view)
                    self.assertIn("**object**", markdown)
                    self.assertIn("**java.lang.Integer**", markdown)
                    if view is ReportView.OVERVIEW:
                        self.assertNotIn("extra:", styled.plain)
                        self.assertNotIn("extra:", markdown)
                        self.assertIn("Contract: producer/openapi.json", styled.plain)
                    else:
                        self.assertIn(finding.issue, styled.plain)
                        self.assertIn("Consumer: consumer", styled.plain)
                        self.assertIn("Compared declarations:", styled.plain)
            self.assertEqual(finding.to_dict(), original)
            self.assertEqual(analysis.exit_code, 1)
            self.assertEqual(finding, replace(finding, presentation=None))

    async def test_request_type_mismatch_highlights_facts_and_retains_field_declaration(self):
        with TemporaryDirectory(prefix="maze-review-") as temporary:
            target = Path(temporary) / "project"
            shutil.copytree(FIXTURES / "labeled/cross-service/quarkus-request-dto-mismatch", target)
            with patch.dict(os.environ, tool_environment()):
                result = await RestCompatibilityValidator().validate(target)
            self.assertEqual(len(result.violations), 1)
            finding = result.violations[0]
            original = finding.to_dict()
            self.assertEqual(
                finding.issue,
                "producer request field name (boolean) is incompatible with consumer Item.name (java.lang.String).",
            )
            # Rendering must use captured analysis facts, even after the checkout changes.
            (target / "consumer/src/main/java/Item.java").write_text("changed\n")
            analysis = AnalysisReport((result,))
            with patch.dict(os.environ):
                os.environ.pop("NO_COLOR", None)
                for view in ReportView:
                    output = StringIO()
                    TextReporter(use_color=True, width=160, view=view).render(
                        analysis, stream=output
                    )
                    styled = Text.from_ansi(output.getvalue())
                    self.assertIn("1 │ public record Item(String name) {}", styled.plain)
                    self.assertIn(finding.issue, styled.plain)
                    for value in ("boolean", "java.lang.String", "Item.name"):
                        start = styled.plain.index(value)
                        self.assertTrue(
                            any(
                                span.start <= start
                                and span.end >= start + len(value)
                                and span.style.bold
                                and span.style.color.number == 9
                                for span in styled.spans
                            ),
                            value,
                        )
                    markdown = MarkdownReporter().render(analysis, view)
                    self.assertIn("**boolean**", markdown)
                    self.assertIn("**java.lang.String**", markdown)
            output = StringIO()
            with patch.dict(os.environ, {"NO_COLOR": "1"}):
                TextReporter(use_color=True, width=160).render(analysis, stream=output)
            self.assertNotIn("\x1b[", output.getvalue())
            self.assertIn(finding.issue, output.getvalue())
            self.assertEqual(finding.to_dict(), original)
            self.assertEqual(finding, replace(finding, presentation=None))
            self.assertEqual(analysis.exit_code, 1)

    async def test_real_evidence_groups_survive_preparation_and_views_leave_gate_unchanged(
        self,
    ) -> None:
        with microservices() as target, patch.dict(os.environ, tool_environment()):
            proto = (
                'syntax="proto3"; package shop; message Request {} '
                "message Reply { string name=1; string label=2; } "
                "service Shop { rpc Get(Request) returns(Reply); }"
            )
            for service in ("orders", "payments"):
                (target / service / "shop.proto").write_text(proto)
            (target / "payments/shop.proto").write_text(
                proto.replace("string name", "bool name").replace("string label", "bool label")
            )
            (target / "orders/src/main/java/Item.java").write_text(
                "public record Item(String count, String active) {}"
            )
            (target / "orders/src/main/java/Client.java").write_text(
                '@org.springframework.cloud.openfeign.FeignClient(name="payments") interface Client { @GetMapping("/items") Item fetch(); }'
            )
            (target / "payments/openapi.json").write_text(
                json.dumps(
                    {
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
                                                        "properties": {
                                                            "count": {"type": "integer"},
                                                            "active": {"type": "boolean"},
                                                        },
                                                    }
                                                }
                                            },
                                        }
                                    }
                                }
                            }
                        },
                    }
                )
            )
            prepared = await prepare(target, BASELINE)
            artifact = target.parent / "prepared"
            prepared.save(artifact)
            restored = PreparedAnalysis.load(artifact, target, BASELINE)
            self.assertEqual(prepared.model.contracts, restored.model.contracts)
            self.assertTrue(all(c.paths for c in restored.model.contracts))
            reports = [await analyze(restored, pillar) for pillar in Pillar]
            logical = reports[0]
            assert logical.analysis is not None
            grpc = [
                group
                for group in issue_groups(logical.analysis)
                if group.check_id == "contract.grpc_compatibility"
            ]
            self.assertEqual(len(grpc), 2)  # both replica directions
            self.assertTrue(all(len(group.findings) >= 2 for group in grpc))
            self.assertEqual(
                {
                    entity.value
                    for group in grpc
                    for entity in group.entities
                    if entity.label == "Compared contracts"
                },
                {"orders/shop.proto", "payments/shop.proto"},
            )
            rest = [
                group
                for group in issue_groups(logical.analysis)
                if group.check_id == "contract.rest_compatibility"
            ]
            self.assertTrue(any(len(group.findings) == 2 for group in rest))
            self.assertTrue(
                any(
                    entity.value == "payments/openapi.json"
                    for group in rest
                    for entity in group.entities
                )
            )
            baseline_decision = DecisionPolicy().evaluate(
                [r.to_dict() for r in reports], {"local": "local"}
            )
            for view in ReportView:
                serialized = []
                for report in reports:
                    directory = target.parent / view.value / report.pillar.value
                    write_pillar(report, directory, source_root=target, view=view)
                    serialized.append(json.loads((directory / "report.json").read_text()))
                self.assertEqual(
                    DecisionPolicy().evaluate(serialized, {"local": "local"}), baseline_decision
                )
                self.assertEqual(serialized, [r.to_dict() for r in reports])
                output = (target.parent / view.value / "logical/report.txt").read_text()
                self.assertIn(
                    "payments's response for GET /items differs from what orders expects.",
                    " ".join(output.split()),
                )
                self.assertIn(
                    "orders and payments declare different gRPC schemas for shop.Shop.",
                    " ".join(output.split()),
                )
                for evidence in (
                    "count",
                    "active",
                    "payments/openapi.json",
                    "orders/shop.proto",
                    "payments/shop.proto",
                    "╭─",
                ):
                    self.assertIn(evidence, output)
                summary = (target.parent / view.value / "logical/summary.md").read_text()
                self.assertIn("#### ERROR:", summary.split("<details>")[0])
                self.assertNotIn("#### G", summary.split("<details>")[0])
                self.assertIn("1 |", summary.split("<details>")[0])
            altered = restored.to_dict()
            altered["spec_paths"]["payments"] = ["../outside.json"]
            invalid = target.parent / "invalid.json"
            invalid.write_text(json.dumps(altered))
            with self.assertRaisesRegex(ValueError, "contract paths"):
                PreparedAnalysis.load(invalid, target, BASELINE)
