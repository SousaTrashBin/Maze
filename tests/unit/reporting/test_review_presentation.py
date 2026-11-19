"""Compiler-style review output preserves observations, coordinates and policy."""

import json
import os
import unittest
from dataclasses import asdict, replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from rich.cells import cell_len
from rich.text import Text

from orchestrator.core.analysis.checks import LogicalCheckId, required_check_ids
from orchestrator.core.analysis.settings import LogicalAnalysisSettings
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import (
    AnalysisReport,
    LogicalScope,
    Severity,
    ValidationResult,
    Violation,
)
from orchestrator.pipeline.models import Pillar, PillarReport, PillarStatus
from orchestrator.pipeline.policy import DecisionPolicy
from orchestrator.pipeline.reporting import write_report
from orchestrator.reporting.explanations import explain
from orchestrator.reporting.grouping import ReportView, issue_groups, overview_category
from orchestrator.reporting.markdown import MarkdownReporter
from orchestrator.reporting.terminal import TextReporter


def report(check: str, category: str, *entities: ReportEntity) -> AnalysisReport:
    return AnalysisReport(
        (
            ValidationResult(
                validator_name="Example check",
                check_id=check,
                violations=(
                    Violation(
                        severity=Severity.ERROR,
                        file="orders/Client.java",
                        line_number=8,
                        line_content="call();",
                        issue="Original observation: exact difference.",
                        rule_id="maze:example-rule",
                        tool_message="Original analyzer message.",
                        presentation=FindingPresentation(
                            identity=("operation",),
                            title="Generic title",
                            category=category,
                            entities=entities,
                        ),
                    ),
                ),
            ),
        )
    )


def text(analysis: AnalysisReport, *, width: int = 160) -> str:
    output = StringIO()
    TextReporter(width=width).render(analysis, stream=output)
    return output.getvalue()


class ReviewPresentationTests(unittest.TestCase):
    def test_saved_views_preserve_passing_and_blocking_policy_outcomes(self) -> None:
        scope = LogicalScope.MICROSERVICE_CORE
        settings = LogicalAnalysisSettings(scope=scope)
        base = tuple(
            ValidationResult(validator_name="Check", check_id=check)
            for check in sorted(required_check_ids(scope))
        )
        warning = report("custom", "custom").results[0].violations[0]
        cases = (
            ((), None, (), True),
            ((replace(warning, severity=Severity.WARNING),), None, (), True),
            ((warning,), None, (), False),
            ((), "Scanner failed", (), False),
            (
                (),
                None,
                (
                    CoverageIssue(
                        CoverageReason.UNKNOWN_SCHEMA, "Client.java", 8, "Unknown request"
                    ),
                ),
                True,
            ),
        )
        with TemporaryDirectory() as temporary:
            for index, (findings, failure, gaps, allowed) in enumerate(cases):
                analysis = AnalysisReport(
                    (
                        replace(
                            base[0], violations=findings, failure_reason=failure, coverage=gaps
                        ),
                        *base[1:],
                    ),
                    scope,
                )
                reports = tuple(
                    PillarReport(
                        pillar,
                        (
                            PillarStatus.INCOMPLETE
                            if failure
                            else PillarStatus.FAILED
                            if analysis.exit_code
                            else PillarStatus.PASSED
                        )
                        if pillar is Pillar.LOGICAL
                        else PillarStatus.NOT_IMPLEMENTED,
                        "source",
                        "rules",
                        analysis if pillar is Pillar.LOGICAL else None,
                        analysis_settings=settings if pillar is Pillar.LOGICAL else None,
                    )
                    for pillar in Pillar
                )
                original = [pillar.to_dict() for pillar in reports]
                policy = DecisionPolicy(expected_settings=settings)
                expected = policy.evaluate(reports)
                self.assertEqual(expected.allowed, allowed)
                for view in ReportView:
                    directory = Path(temporary) / str(index) / view
                    write_report(reports, expected, directory, target_name="fixture", view=view)
                    saved = json.loads((directory / "report.json").read_text())
                    self.assertEqual(saved["reports"], original)
                    self.assertEqual(policy.evaluate(reports), expected)

    def test_rest_titles_use_categories_and_known_roles_not_message_parsing(self) -> None:
        entities = (
            ReportEntity("Consumer", "Orders"),
            ReportEntity("Producer", "Payments"),
            ReportEntity("Request", "POST /items"),
            ReportEntity("Producer contracts", "payments/openapi.yaml"),
        )
        cases = (
            (
                "missing route",
                "Possible HTTP route mismatch",
                "gateway rewrites",
            ),
            (
                "missing operation",
                "Possible HTTP method mismatch",
                "HTTP method",
            ),
            (
                "request shape",
                "Orders's request for POST /items differs from Payments's contract.",
                "serialization",
            ),
            (
                "response shape",
                "Payments's response for POST /items differs from what Orders expects.",
                "deserialization",
            ),
            (
                "required header parameter",
                "Required header not declared by consumer",
                "interceptor",
            ),
        )
        for category, title, guidance in cases:
            with self.subTest(category=category):
                analysis = report("contract.rest_compatibility", category, *entities)
                explanation = explain(issue_groups(analysis)[0])
                self.assertEqual(explanation.title, title)
                output = text(analysis)
                markdown = MarkdownReporter().render(analysis)
                for phrase in (
                    "Original observation: exact difference.",
                    "payments/openapi.yaml",
                    "orders/Client.java:8",
                ):
                    self.assertIn(phrase, output)
                    self.assertIn(phrase, markdown)
                self.assertIn(guidance, explanation.review)
                for removed in (
                    "Captured context",
                    "Why it matters",
                    "What to review",
                    "Uncertainty",
                ):
                    self.assertNotIn(removed, output)
                    self.assertNotIn(removed, markdown)
                # Request category contains no structured field identity or failure subtype.
                self.assertNotIn("required field", explanation.title)
                self.assertNotIn("Original analyzer message.", output)

    def test_missing_or_conflicting_entities_do_not_invent_roles(self) -> None:
        analysis = report(
            "contract.rest_compatibility", "missing route", ReportEntity("Consumer", "Orders")
        )
        original = analysis.results[0].violations[0]
        invented = replace(
            original, issue="Orders calls POST /fake, which Payments does not declare."
        )
        changed = replace(analysis, results=(replace(analysis.results[0], violations=(invented,)),))
        self.assertEqual(
            explain(issue_groups(analysis)[0]).title, explain(issue_groups(changed)[0]).title
        )
        self.assertNotIn("Payments", explain(issue_groups(changed)[0]).title)
        conflict = report(
            "contract.rest_compatibility",
            "missing route",
            ReportEntity("Consumer", "Orders"),
            ReportEntity("Consumer", "Billing"),
            ReportEntity("Producer", "Payments"),
            ReportEntity("Request", "POST /items"),
        )
        self.assertEqual(
            explain(issue_groups(conflict)[0]).title,
            "Possible HTTP route mismatch",
        )
        fallback = replace(
            analysis,
            results=(
                replace(analysis.results[0], violations=(replace(original, presentation=None),)),
            ),
        )
        self.assertIn("Original observation: exact difference.", text(fallback))
        self.assertNotIn("POST", explain(issue_groups(fallback)[0]).title)

    def test_rest_shape_overview_keeps_contract_and_full_views_keep_roles(self):
        for category in ("request shape", "response shape"):
            with self.subTest(category=category):
                entities = (
                    ReportEntity("Consumer", "Orders"),
                    ReportEntity("Producer", "Payments"),
                    ReportEntity("Request", "GET /items"),
                    ReportEntity("Producer contracts", "payments/openapi.yaml"),
                    ReportEntity("Comparison", "producer → consumer response"),
                )
                analysis = report("contract.rest_compatibility", category, *entities)
                output = text(analysis)
                markdown = MarkdownReporter().render(analysis)
                self.assertIn("Contract: payments/openapi.yaml", output)
                self.assertIn("- Contract:", markdown)
                self.assertIn("GET /items", output)
                for label in ("Consumer:", "Producer:", "Request:", "Compared declarations:"):
                    self.assertNotIn(label, output)
                    self.assertNotIn(label, markdown)
                for view in (ReportView.DETAILED, ReportView.DEBUG):
                    full = StringIO()
                    TextReporter(view=view, width=160).render(analysis, stream=full)
                    self.assertIn("Consumer: Orders", full.getvalue())
                    self.assertIn("Producer: Payments", full.getvalue())
                    self.assertIn("Request: GET /items", full.getvalue())
                    self.assertIn("Compared declarations:", full.getvalue())
                    full_markdown = MarkdownReporter().render(analysis, view)
                    self.assertIn("Consumer:", full_markdown)
                    self.assertIn("Request:", full_markdown)
        # Ambiguous roles must stay visible when a title cannot carry that context.
        conflict = report(
            "contract.rest_compatibility",
            "response shape",
            *entities,
            ReportEntity("Consumer", "Billing"),
        )
        self.assertIn("Consumer: Orders", text(conflict))
        self.assertIn("Consumer: Billing", text(conflict))

    def test_grpc_preserves_both_sides_direction_and_unresolved_roles(self) -> None:
        entities = (
            ReportEntity("Reference service", "orders"),
            ReportEntity("Compared service", "payments"),
            ReportEntity("RPC service", "shop.Shop"),
            ReportEntity("Reference contracts", "orders/shop.proto"),
            ReportEntity("Compared contracts", "payments/shop.proto"),
            ReportEntity("Comparison", "replica; client/server roles unresolved"),
        )
        analysis = report("contract.grpc_compatibility", "FIELD_SAME_TYPE", *entities)
        output = text(analysis)
        self.assertIn("gRPC replica contract disagreement", output)
        self.assertIn("client/server roles unresolved", output)
        for phrase in (
            "Reference contracts: orders/shop.proto",
            "Compared contracts: payments/shop.proto",
            "Original observation",
        ):
            self.assertIn(phrase, output)
        self.assertNotIn("extra:", output)
        self.assertNotIn("Client/server roles unresolved", output)
        for view in (ReportView.DETAILED, ReportView.DEBUG):
            full = StringIO()
            TextReporter(view=view, width=160).render(analysis, stream=full)
            self.assertIn("RPC service: shop.Shop", full.getvalue())
            self.assertIn("Client/server roles unresolved", full.getvalue())
            self.assertIn(
                "Client/server roles unresolved", MarkdownReporter().render(analysis, view)
            )
        conflict = report(
            "contract.grpc_compatibility",
            "FIELD_SAME_TYPE",
            *entities,
            ReportEntity("Reference service", "billing"),
        )
        self.assertIn("Reference service: billing", text(conflict))
        self.assertIn("Reference service: orders", text(conflict))
        baseline = report(
            "contract.grpc_compatibility",
            "RPC_NO_DELETE",
            *entities[:-1],
            ReportEntity("Comparison", "baseline → current"),
        )
        explanation = explain(issue_groups(baseline)[0])
        self.assertIn("updated gRPC schema", explanation.title)
        self.assertIn("does not identify an RPC operation", explanation.uncertainty)

    def test_openapi_removal_requires_an_exact_rule_identity(self) -> None:
        entities = (
            ReportEntity("Service", "Orders"),
            ReportEntity("Operation", "POST /orders"),
            ReportEntity("Comparison", "baseline → current"),
            ReportEntity("Baseline contracts", "baseline/orders.yaml"),
            ReportEntity("Current contracts", "orders/openapi.yaml"),
        )
        removed = report("contract.openapi_diff", "api-path-removed-without-deprecation", *entities)
        self.assertEqual(
            explain(issue_groups(removed)[0]).title,
            "Orders's updated API contract removes POST /orders.",
        )
        other = report("contract.openapi_diff", "response-property-type-changed", *entities)
        self.assertNotIn("removes", explain(issue_groups(other)[0]).title)
        self.assertIn("consumer use", explain(issue_groups(removed)[0]).review)
        self.assertIn("Before: baseline/orders.yaml", text(removed))
        self.assertIn("After: orders/openapi.yaml", text(removed))
        self.assertIn("Original observation: exact difference.", text(removed))
        self.assertNotIn("extra:", text(removed))

    def test_openapi_compaction_requires_unambiguous_context_and_exact_boilerplate(self) -> None:
        entities = (
            ReportEntity("Service", "Orders"),
            ReportEntity("Operation", "POST /orders"),
            ReportEntity("Comparison", "baseline → current"),
            ReportEntity("Baseline contracts", "baseline/orders.yaml"),
            ReportEntity("Current contracts", "orders/openapi.yaml"),
        )
        original = report(
            "contract.openapi_diff", "api-path-removed-without-deprecation", *entities
        )
        boilerplate = "OpenAPI compatibility: api path removed without deprecation"
        result = original.results[0]
        finding = replace(
            result.violations[0],
            issue=boilerplate,
            rule_id="maze:oasdiff-api-path-removed-without-deprecation",
        )
        compact = replace(original, results=(replace(result, violations=(finding,)),))
        self.assertNotIn(boilerplate, text(compact))
        self.assertNotIn(boilerplate, MarkdownReporter().render(compact))
        for view in (ReportView.DETAILED, ReportView.DEBUG):
            output = StringIO()
            TextReporter(view=view, width=160).render(compact, stream=output)
            self.assertIn(boilerplate, output.getvalue())
            self.assertIn("Service: Orders", output.getvalue())
            self.assertIn("Baseline contracts: baseline/orders.yaml", output.getvalue())
            self.assertIn(boilerplate, MarkdownReporter().render(compact, view))
        assert finding.presentation is not None
        for context in (
            entities[1:],  # Missing service.
            entities[:2] + entities[3:],  # Missing comparison direction.
            (*entities, ReportEntity("Service", "Billing")),
            (*entities, ReportEntity("Operation", "GET /orders")),
            tuple(replace(e, value="document") if e.label == "Operation" else e for e in entities),
        ):
            with self.subTest(context=context):
                fallback = replace(
                    finding, presentation=replace(finding.presentation, entities=context)
                )
                analysis = replace(original, results=(replace(result, violations=(fallback,)),))
                self.assertIn(boilerplate, text(analysis))
                self.assertIn("Baseline contracts:", text(analysis))
                self.assertIn(boilerplate, MarkdownReporter().render(analysis))
        for changed in (
            replace(finding, issue=boilerplate + "; consumers must migrate"),
            replace(finding, rule_id="unknown.rule"),
            replace(finding, presentation=replace(finding.presentation, category="other-change")),
        ):
            analysis = replace(original, results=(replace(result, violations=(changed,)),))
            from orchestrator.reporting.view_model import report_view

            selected = report_view(analysis, ReportView.OVERVIEW)
            self.assertIn(
                changed.issue, [f.issue for f in selected.groups[0].evidence.observations]
            )
            self.assertIn(changed.rule_id, text(analysis))

    def test_structural_concerns_name_relationship_and_allow_intentional_design(self) -> None:
        services = ReportEntity("Services", "Orders, Billing", ("Orders", "Billing"))
        cycle = report(
            "graph.cyclic_dependency",
            "dependency cycle",
            services,
            ReportEntity("Witness path", "Orders → Billing → Orders"),
        )
        shared = report(
            "infra.shared_persistency",
            "shared database",
            services,
            ReportEntity("Database", "postgres://data/orders"),
        )
        self.assertIn("Orders and Billing form a dependency cycle.", text(cycle))
        self.assertIn("Orders → Billing → Orders", text(cycle))
        self.assertIn("intentional", explain(issue_groups(cycle)[0]).review)
        self.assertIn(
            "does not prove execution order or a runtime deadlock",
            explain(issue_groups(cycle)[0]).uncertainty,
        )
        self.assertIn("Orders and Billing reference the same database.", text(shared))
        self.assertIn("Database: postgres://data/orders", text(shared))
        self.assertNotIn("Individual connection locations were not retained", text(shared))

    def test_failures_coverage_and_clean_scope_have_distinct_messages(self) -> None:
        clean = AnalysisReport((ValidationResult(validator_name="Clean"),))
        self.assertIn("No findings in the analyzed scope", text(clean))
        self.assertNotIn("does not prove application correctness", text(clean))
        incomplete = AnalysisReport(
            (
                ValidationResult(validator_name="Scanner", failure_reason="Tool unavailable"),
                ValidationResult(validator_name="Diff", skipped_reason="No baseline"),
                ValidationResult(
                    validator_name="REST",
                    coverage=tuple(
                        CoverageIssue(
                            CoverageReason.UNKNOWN_SCHEMA, "Client.java", i, f"Unknown body {i}"
                        )
                        for i in range(1, 6)
                    ),
                ),
            )
        )
        output = text(incomplete)
        self.assertIn("0 findings (0 errors, 0 warnings, 0 informational)", output)
        self.assertIn("Affected checks: Scanner", output)
        self.assertIn("Skipped: Diff", output)
        self.assertIn("No baseline", output)
        self.assertIn("Analysis limits", output)
        for hidden in ("Coverage limit:", "Unknown body", "UNKNOWN_SCHEMA"):
            self.assertNotIn(hidden, output)
        self.assertIn("Coverage    Partial", output)
        self.assertIn("--view detailed", output)
        markdown = MarkdownReporter().render(incomplete)
        self.assertIn("Skipped: Diff", markdown)
        self.assertIn("No baseline", markdown)
        self.assertIn("### Analysis limits", markdown)
        self.assertNotIn("Unknown body", markdown)
        for view in (ReportView.DETAILED, ReportView.DEBUG):
            detailed = StringIO()
            TextReporter(view=view, width=160).render(incomplete, stream=detailed)
            self.assertIn("not a defect finding in the application", detailed.getvalue())
            self.assertIn("Analysis limits", detailed.getvalue())
            self.assertIn("Skipped: Diff", detailed.getvalue())
            self.assertIn("No baseline", MarkdownReporter().render(incomplete, view))
            for i in range(1, 6):
                self.assertIn(f"Unknown body {i}", detailed.getvalue())
                self.assertIn(f"Unknown body {i}", MarkdownReporter().render(incomplete, view))

    def test_wrapping_keeps_paths_evidence_and_plain_text_readable(self) -> None:
        analysis = report(
            "contract.rest_compatibility",
            "request shape",
            ReportEntity("Consumer", "Orders"),
            ReportEntity("Producer", "Payments"),
            ReportEntity("Request", "POST /items"),
            ReportEntity("Producer contracts", "payments/" + "long/" * 20 + "contract.yaml"),
        )
        output = StringIO()
        TextReporter(width=48, view=ReportView.DETAILED).render(analysis, stream=output)
        output = output.getvalue()
        self.assertLessEqual(max(map(len, output.splitlines())), 48)
        self.assertNotIn("\033[", output)
        self.assertNotIn("= Consumer", output)
        self.assertIn("8 │ call();", output)
        self.assertNotIn("    -   ", output)

    def test_rich_colors_frames_and_unicode_wrap_preserve_plain_evidence(self) -> None:
        analysis = report("custom.check", "custom", ReportEntity("Service", "注文サービス"))
        outputs = []
        with patch.dict(os.environ, {"TERM": "dumb", "FORCE_COLOR": "1"}):
            os.environ.pop("NO_COLOR", None)
            for color in (False, True):
                stream = StringIO()
                TextReporter(use_color=color, width=48, view=ReportView.DETAILED).render(
                    analysis, stream=stream
                )
                output = stream.getvalue()
                outputs.append(output)
                plain = Text.from_ansi(output).plain
                self.assertLessEqual(max(cell_len(line) for line in plain.splitlines()), 48)
                for evidence in (
                    "注文サービス",
                    "╭─ orders/Client.java:8",
                    "8 │ call();",
                    "call();",
                    "orders/Client.java:8",
                ):
                    self.assertIn(evidence, plain)
            self.assertNotIn("\x1b", outputs[0])
            self.assertIn("\x1b", outputs[1])
            self.assertEqual(Text.from_ansi(outputs[1]).plain, outputs[0])
            with patch.dict(os.environ, {"NO_COLOR": "1"}):
                stream = StringIO()
                TextReporter(use_color=True, width=48, view=ReportView.DETAILED).render(
                    analysis, stream=stream
                )
                self.assertEqual(stream.getvalue(), outputs[0])

    def test_markdown_escapes_repository_text_and_preserves_original_messages_in_debug(
        self,
    ) -> None:
        analysis = report(
            "custom.check",
            "custom",
            ReportEntity("Resource", "<details> [bad](javascript:alert(1))"),
        )
        finding = replace(
            analysis.results[0].violations[0],
            issue="<script>alert(1)</script> **fake**",
            line_content="```\n</details>",
            tool_message="```\noriginal",
        )
        analysis = replace(analysis, results=(replace(analysis.results[0], violations=(finding,)),))
        overview = MarkdownReporter().render(analysis)
        self.assertNotIn("<script>", overview)
        self.assertIn("&lt;script&gt;", overview)
        self.assertIn("\\*\\*fake\\*\\*", overview)
        debug = MarkdownReporter().render(analysis, ReportView.DEBUG)
        self.assertIn("  ````text\n  ```\n  original\n  ````", debug)
        self.assertIn("### Check diagnostics", debug)

    def test_plain_source_locations_need_no_checkout_or_git(self):
        from contextlib import ExitStack

        analysis = report(
            "contract.openapi_diff",
            "api-path-removed-without-deprecation",
            ReportEntity("Service", "Orders"),
            ReportEntity("Operation", "POST /orders"),
            ReportEntity("Comparison", "baseline → current"),
            ReportEntity("Baseline contracts", "api file.yaml"),
            ReportEntity("Current contracts", "api file.yaml"),
        )
        original = analysis.results[0].to_dict()
        reporter = MarkdownReporter(source_root=Path("/captured"))
        with ExitStack() as stack:
            git = stack.enter_context(
                patch(
                    "subprocess.run",
                    side_effect=AssertionError("No Git discovery during reporting"),
                )
            )
            for operation in (
                "open",
                "read_bytes",
                "read_text",
                "resolve",
                "exists",
                "is_file",
                "is_dir",
                "rglob",
            ):
                stack.enter_context(
                    patch.object(
                        Path,
                        operation,
                        side_effect=AssertionError("No source access during reporting"),
                    )
                )
            location = reporter._location("/captured/api file.yaml", 3)
            self.assertIn("api file.yaml:3", location)
            self.assertNotIn("/captured", location)
            self.assertNotIn("](", location)
            for view in ReportView:
                markdown = reporter.render(analysis, view)
                if view is ReportView.OVERVIEW:
                    self.assertIn("Before:", markdown)
                    self.assertIn("After:", markdown)
                else:
                    self.assertIn("Baseline contracts:", markdown)
                    self.assertIn("Current contracts:", markdown)
                self.assertIn("api file.yaml", markdown)
                self.assertNotIn("github.com", markdown)
                self.assertNotIn("/blob/", markdown)
            git.assert_not_called()
        self.assertEqual(analysis.results[0].to_dict(), original)


class ExplanationWordingTests(unittest.TestCase):
    def test_every_check_has_specific_review_guidance_and_an_explicit_limit(self):
        # Check semantic limits, rather than freezing every sentence of product prose.
        limits = {
            LogicalCheckId.HARDCODED_ENDPOINTS: "intent",
            LogicalCheckId.CLIENT_RESILIENCE: "runtime protection",
            LogicalCheckId.SHARED_PERSISTENCY: "shared tables",
            LogicalCheckId.SHARED_LIBRARIES: "libraries rather than services",
            LogicalCheckId.API_VERSIONING: "complete versioning strategy",
            LogicalCheckId.GRPC_COMPATIBILITY: "bindings",
            LogicalCheckId.OPENAPI_DIFF: "which consumers",
            LogicalCheckId.PROVIDER_SPEC_DRIFT: "deployed behavior",
            LogicalCheckId.REST_COMPATIBILITY: "adapter",
            LogicalCheckId.CYCLIC_DEPENDENCY: "runtime deadlock",
            LogicalCheckId.MESSAGE_CHAINS: "request trace",
            LogicalCheckId.HUBLIKE_DEPENDENCY: "runtime bottleneck",
            LogicalCheckId.CHATTY_CALLS: "energy cost",
            LogicalCheckId.OPENAPI_TOOLING: "transitive dependencies",
            LogicalCheckId.PROTOBUF_DECLARATIONS: "cross-service incompatibility",
            LogicalCheckId.JSON_VALIDATION: "Runtime validation",
            LogicalCheckId.CONTROLLER_LAYERING: "CRUD-oriented",
            LogicalCheckId.CI_DECLARATIONS: "hosted pipeline",
            LogicalCheckId.GATEWAY_DECLARATIONS: "deployed routing",
            LogicalCheckId.HEALTH_DECLARATIONS: "runtime health",
            LogicalCheckId.SERVICE_SIZE: "energy use",
            LogicalCheckId.OBSERVABILITY_DECLARATIONS: "runtime logging",
            LogicalCheckId.ESB_USAGE: "runtime traffic",
            LogicalCheckId.TOO_MANY_STANDARDS: "recognized Maven dependencies",
            LogicalCheckId.WRONG_CUTS: "business domain",
            LogicalCheckId.SERVICE_INTIMACY: "datasource declarations",
            LogicalCheckId.MANUAL_CONFIGURATION: "Platform-level configuration",
            LogicalCheckId.MULTIPLE_INSTANCES_PER_HOST: "outside the repository",
            LogicalCheckId.NO_HEALTH_CHECK: "configured outside the repository",
            LogicalCheckId.LOCAL_LOGGING: "Platform log collection",
            LogicalCheckId.INSUFFICIENT_MONITORING: "Agents attached",
            LogicalCheckId.TIMEOUTS: "Only literal values",
            LogicalCheckId.MICROSERVICE_GREEDY: "business domain",
        }
        self.assertEqual(set(limits), set(LogicalCheckId))
        for check, limit in limits.items():
            with self.subTest(check=check):
                analysis = report(check, "source observation", ReportEntity("Service", "Orders"))
                before = asdict(analysis)
                explanation = explain(issue_groups(analysis)[0])
                self.assertTrue(explanation.consequence)
                self.assertTrue(explanation.review)
                self.assertNotIn("Review the source evidence and rule", explanation.review)
                self.assertIn(limit, explanation.uncertainty)
                for view in (ReportView.DETAILED, ReportView.DEBUG):
                    text = StringIO()
                    TextReporter(view=view, width=240).render(analysis, stream=text)
                    markdown = MarkdownReporter().render(analysis, view)
                    for output in (text.getvalue(), markdown):
                        self.assertIn("Original observation: exact difference.", output)
                        self.assertIn(explanation.review, output)
                        if view is ReportView.DEBUG:
                            self.assertIn(explanation.uncertainty, output)
                        else:
                            self.assertNotIn(explanation.uncertainty, output)
                self.assertEqual(asdict(analysis), before)

    def test_validation_guidance_allows_manual_validation_and_does_not_claim_failure(self):
        analysis = report(LogicalCheckId.JSON_VALIDATION, "validation annotation")
        explanation = explain(issue_groups(analysis)[0])
        self.assertEqual(explanation.title, "No cascaded validation annotation declared")
        self.assertIn("explicit or custom validation", explanation.review)
        self.assertIn("unverified", explanation.uncertainty)
        self.assertNotIn("unvalidated", str(explanation).casefold())

    def test_rest_review_uses_typed_roles_even_when_raw_message_suggests_another_method(self):
        analysis = report(
            LogicalCheckId.REST_COMPATIBILITY,
            "missing operation",
            ReportEntity("Consumer", "Orders"),
            ReportEntity("Producer", "Payments"),
            ReportEntity("Request", "POST /items"),
        )
        original = analysis.results[0]
        altered = replace(
            analysis,
            results=(
                replace(
                    original,
                    violations=(replace(original.violations[0], issue="DELETE is required"),),
                ),
            ),
        )
        explanation = explain(issue_groups(analysis)[0])
        self.assertEqual(explanation, explain(issue_groups(altered)[0]))
        self.assertIn("Orders calls POST /items", explanation.consequence)
        self.assertNotIn("DELETE", str(explanation))

    def test_section_labels_describe_review_purpose_without_reclassifying_findings(self):
        for check, section in (
            (LogicalCheckId.REST_COMPATIBILITY, "Contract and correctness concerns"),
            (LogicalCheckId.MESSAGE_CHAINS, "Architecture and protection concerns"),
            (LogicalCheckId.HARDCODED_ENDPOINTS, "Destination inventory"),
        ):
            with self.subTest(check=check):
                analysis = report(check, "source observation")
                before = asdict(analysis)
                group = issue_groups(analysis, overview=True)[0]
                self.assertEqual(overview_category(group), section)
                self.assertEqual(group.findings, analysis.results[0].violations)
                self.assertEqual(asdict(analysis), before)
