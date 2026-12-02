"""Grouping is evidence-based, lossless and independent of gate decisions."""

import json
import re
import unittest
from contextlib import redirect_stderr
from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import AnalysisReport, Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.pipeline.cli import parser
from orchestrator.pipeline.models import GateDecision, Pillar, PillarReport, PillarStatus
from orchestrator.pipeline.reporting import write_report
from orchestrator.reporting.grouping import ReportView, issue_groups
from orchestrator.reporting.markdown import MarkdownReporter
from orchestrator.reporting.terminal import TextReporter
from orchestrator.reporting.view_model import report_view


def finding(
    identity: tuple[str, ...], category: str = "field type", severity: Severity = Severity.WARNING
) -> Violation:
    return Violation(
        severity=severity,
        file="consumer/shop.proto",
        line_number=0,
        line_content="shop.Shop",
        issue=f"Individual change {category}",
        rule_id="maze:buf-example",
        tool_message="original tool output",
        presentation=FindingPresentation(
            identity=identity,
            title="gRPC contract disagreement",
            category=category,
            entities=(ReportEntity("RPC service", "shop.Shop"),),
        ),
    )


def rendered(report: AnalysisReport, view: ReportView) -> str:
    output = StringIO()
    TextReporter(view=view, width=160).render(report, stream=output)
    return output.getvalue()


class ReportViewTests(unittest.TestCase):
    def test_graph_overview_groups_preserve_detailed_findings_and_notices(self):
        chains = tuple(
            replace(
                finding(("orders", peer, "billing", "inventory"), "dependency path"),
                rule_id=RuleId.CHAIN,
                issue="Message-chain structural candidate; execution order is unknown.",
                presentation=FindingPresentation(
                    identity=("orders", peer, "billing", "inventory"),
                    title="Message-chain dependency candidate",
                    category="dependency path",
                    entities=(
                        ReportEntity("Dependency path", f"orders → {peer} → billing → inventory"),
                    ),
                ),
            )
            for peer in ("a", "b", "c", "d", "e")
        )
        hubs = tuple(
            replace(
                finding(("orders", direction), f"{direction} degree"),
                rule_id=rule,
                presentation=FindingPresentation(
                    identity=("orders", direction),
                    title="Hub-like dependency candidate",
                    category=f"{direction} degree",
                    entities=(
                        ReportEntity("Service", "orders"),
                        ReportEntity("Degree / threshold", value),
                    ),
                ),
            )
            for direction, rule, value in (
                ("incoming", RuleId.FAN_IN, "6 / 5"),
                ("outgoing", RuleId.FAN_OUT, "8 / 5"),
            )
        )
        budget = replace(
            finding(("budget",)),
            rule_id=RuleId.CHAIN_BUDGET,
            presentation=None,
            issue="Chain search budget reached; additional chains may exist.",
        )
        analysis = AnalysisReport(
            (
                ValidationResult(
                    validator_name="Chains",
                    check_id=LogicalCheckId.MESSAGE_CHAINS,
                    violations=(*chains, budget),
                    coverage=(CoverageIssue(CoverageReason.UNSUPPORTED, ".", 0, budget.issue),),
                ),
                ValidationResult(
                    validator_name="Hubs",
                    check_id=LogicalCheckId.HUBLIKE_DEPENDENCY,
                    violations=hubs,
                ),
            )
        )
        original = [r.to_dict() for r in analysis.results]
        overview = report_view(analysis, ReportView.OVERVIEW)
        self.assertEqual(len(overview.groups), 3)
        self.assertEqual(sum(len(r.group.findings) for r in overview.groups), 8)
        chain_review = next(r for r in overview.groups if len(r.group.findings) == 5)
        self.assertEqual(
            [e.value for e in chain_review.entities if e.label.startswith("Example path")],
            [f"orders → {peer} → billing → inventory" for peer in ("a", "b", "c")],
        )
        self.assertIn(ReportEntity("Remaining paths", "2"), chain_review.entities)
        for output in (
            rendered(analysis, ReportView.OVERVIEW),
            MarkdownReporter().render(analysis, ReportView.OVERVIEW),
        ):
            for expected in (
                "5 structural",
                "Remaining paths: 2",
                "Incoming degree / threshold",
                "6 / 5",
                "Outgoing degree / threshold",
                "8 / 5",
                "budget reached",
                "Coverage",
            ):
                self.assertIn(
                    expected.lower(), re.sub(r"[ \t]+", " ", output.replace("`", "")).lower()
                )
        for view in (ReportView.DETAILED, ReportView.DEBUG):
            self.assertEqual(len(report_view(analysis, view).groups), 8)
            for chain in chains:
                self.assertIn(
                    chain.presentation.entities[0].value, MarkdownReporter().render(analysis, view)
                )
        reordered = replace(
            analysis,
            results=tuple(
                replace(r, violations=tuple(reversed(r.violations)))
                for r in reversed(analysis.results)
            ),
        )
        self.assertEqual(
            rendered(analysis, ReportView.OVERVIEW), rendered(reordered, ReportView.OVERVIEW)
        )
        self.assertEqual([r.to_dict() for r in analysis.results], original)
        split = replace(
            analysis,
            results=(
                replace(
                    analysis.results[0],
                    violations=(*chains, replace(chains[0], severity=Severity.ERROR)),
                ),
                analysis.results[1],
            ),
        )
        self.assertEqual(len(report_view(split, ReportView.OVERVIEW).groups), 3)

    def test_graph_remainder_survives_digits_in_starting_service_name(self):
        chains = tuple(
            replace(
                finding(("orders2", peer, "billing", "inventory"), "dependency path"),
                rule_id=RuleId.CHAIN,
                presentation=FindingPresentation(
                    identity=("orders2", peer, "billing", "inventory"),
                    title="Message-chain dependency candidate",
                    category="dependency path",
                    entities=(
                        ReportEntity("Dependency path", f"orders2 → {peer} → billing → inventory"),
                    ),
                ),
            )
            for peer in ("a", "b", "c", "d", "e")
        )
        analysis = AnalysisReport(
            (
                ValidationResult(
                    validator_name="Chains",
                    check_id=LogicalCheckId.MESSAGE_CHAINS,
                    violations=chains,
                ),
            )
        )
        self.assertIn("Remaining paths: 2", rendered(analysis, ReportView.OVERVIEW))

    def test_missing_provider_input_advice_uses_supported_source_context_option(self):
        detail = "Provider HTTP prefix is unresolved or composed."
        report = AnalysisReport(
            (
                ValidationResult(
                    validator_name="REST compatibility",
                    coverage=(
                        CoverageIssue(
                            CoverageReason.MISSING_GENERATION_INPUT, "producer", 0, detail
                        ),
                    ),
                ),
            )
        )
        overview = rendered(report, ReportView.OVERVIEW)
        advice = next(line.strip() for line in overview.splitlines() if "Next:" in line)
        self.assertNotIn("doctor", advice)
        self.assertEqual(set(re.findall(r"--[a-z-]+", advice)), {"--deployment-context"})
        settings = parser().parse_args(
            [
                "run",
                "--target",
                "/source",
                "--output",
                "/reports",
                "--deployment-context",
                "context.json",
            ]
        )
        self.assertEqual(settings.deployment_context, Path("context.json"))
        for view in (ReportView.DETAILED, ReportView.DEBUG):
            self.assertIn(detail, rendered(report, view))

    def test_groups_separate_contracts_operations_pairs_direction_baselines_and_severity(
        self,
    ) -> None:
        identity = ("replica", "producer", "consumer", "shop.Shop", "shop.proto")
        findings = (
            finding(identity),
            finding(identity, "field name"),
            finding((*identity[:-1], "other.proto")),
            finding((*identity, "Get")),
            finding((*identity, "Put")),
            finding(("replica", "other", *identity[2:])),
            finding(("replica", "consumer", "producer", *identity[3:])),
            finding(("baseline", *identity[1:])),
            finding(identity, severity=Severity.ERROR),
        )
        report = AnalysisReport(
            (
                ValidationResult(
                    validator_name="gRPC", check_id="contract.grpc", violations=findings
                ),
            )
        )
        groups = issue_groups(report)
        self.assertEqual(len(groups), 8)
        self.assertEqual(sum(len(group.findings) for group in groups), 9)
        self.assertIs(groups[0].severity, Severity.ERROR)
        self.assertEqual(sorted(len(group.findings) for group in groups), [1] * 7 + [2])
        self.assertIn("8 issue groups · 9 findings", rendered(report, ReportView.OVERVIEW))
        self.assertIn("Individual change", rendered(report, ReportView.OVERVIEW))
        details = rendered(report, ReportView.DETAILED)
        self.assertEqual(details.count("rule: maze:buf-example"), 9)
        self.assertNotIn("original tool output", details)
        self.assertEqual(
            rendered(report, ReportView.DEBUG).count("Tool message: original tool output"), 9
        )
        reordered = replace(
            report, results=(replace(report.results[0], violations=tuple(reversed(findings))),)
        )
        for view in ReportView:
            self.assertEqual(rendered(report, view), rendered(reordered, view))
            self.assertEqual(
                MarkdownReporter().render(report, view), MarkdownReporter().render(reordered, view)
            )
            selected = report_view(report, view)
            self.assertEqual(sum(len(review.group.findings) for review in selected.groups), 9)
            self.assertEqual(len(selected.groups), 8)
            shared = next(
                review.group for review in selected.groups if len(review.group.findings) == 2
            )
            self.assertEqual(shared.categories, ("field name", "field type"))

    def test_missing_metadata_remains_singleton_and_every_group_is_shown(self) -> None:
        findings = tuple(
            replace(finding((str(i),)), presentation=None, issue=f"issue {i}") for i in range(110)
        )
        report = AnalysisReport((ValidationResult(validator_name="Custom", violations=findings),))
        self.assertEqual(len(issue_groups(report)), 110)
        self.assertEqual(
            len(re.findall(r"\bG[0-9]{3}\b", rendered(report, ReportView.OVERVIEW))), 110
        )
        # Sharing a file, rule and message alone never claims a shared issue.
        same = replace(
            report, results=(replace(report.results[0], violations=(findings[0], findings[0])),)
        )
        self.assertEqual(len(issue_groups(same)), 2)
        evidence = FindingPresentation(
            identity=None,
            title="Endpoint",
            category="literal",
            entities=(ReportEntity("Service", "orders"),),
        )
        explicit_singletons = replace(
            same,
            results=(
                replace(
                    same.results[0],
                    violations=tuple(
                        replace(f, presentation=evidence) for f in same.results[0].violations
                    ),
                ),
            ),
        )
        self.assertEqual(len(issue_groups(explicit_singletons)), 2)
        self.assertIn("orders", rendered(explicit_singletons, ReportView.OVERVIEW))

    def test_all_views_preserve_json_policy_inputs_and_expose_incompleteness(self) -> None:
        analysis = AnalysisReport(
            (
                ValidationResult(
                    validator_name="gRPC",
                    violations=(finding(("pair",)),),
                    coverage=(
                        CoverageIssue(CoverageReason.UNSUPPORTED, ".", 0, "No client bindings"),
                    ),
                ),
                ValidationResult(validator_name="Diff", skipped_reason="No baseline"),
                ValidationResult(validator_name="Scanner", failure_reason="Unavailable"),
            )
        )
        pillar = PillarReport(Pillar.LOGICAL, PillarStatus.INCOMPLETE, "source", "rules", analysis)
        original = pillar.to_dict()
        with TemporaryDirectory() as temporary:
            for view in ReportView:
                directory = Path(temporary) / view.value
                write_report(
                    (pillar,),
                    GateDecision(False, (), ()),
                    directory,
                    target_name="fixture",
                    view=view,
                )
                self.assertEqual(
                    json.loads((directory / "report.json").read_text())["reports"][0], original
                )
                self.assertEqual(pillar.to_dict(), original)
                selected = report_view(analysis, view)
                self.assertCountEqual([check.result for check in selected.checks], analysis.results)
                self.assertEqual(analysis.exit_code, 1)
                output = (directory / "report.txt").read_text()
                for notice in ("partial", "Unavailable"):
                    self.assertIn(notice.lower(), output.lower())
                if view is ReportView.OVERVIEW:
                    self.assertIn("No baseline", output)
                    self.assertIn("Skipped:", output)
                    self.assertIn("Analysis limits", output)
                    self.assertNotIn("Coverage limit:", output)
                    self.assertNotIn("No client bindings", output)
                else:
                    self.assertIn("No baseline", output)
                    self.assertIn("Coverage limit:", output)
                    self.assertIn("No client bindings", output)
                if view is not ReportView.OVERVIEW:
                    self.assertIn("rule: maze:buf-example", output)
                if view is ReportView.DEBUG:
                    self.assertIn("original tool output", output)
            for unimplemented in (Pillar.SECURITY, Pillar.ENERGY):
                report = PillarReport(
                    unimplemented,
                    PillarStatus.NOT_IMPLEMENTED,
                    "source",
                    "rules",
                    reason="No analyzer",
                )
                write_report(
                    (report,),
                    GateDecision(False, (), ()),
                    Path(temporary) / unimplemented.value,
                    target_name="fixture",
                )
                self.assertIsNone(report.to_dict()["metrics"])
                self.assertIn(
                    f"| {unimplemented.value.title()} | Unavailable |",
                    (Path(temporary) / unimplemented.value / "summary.md").read_text(),
                )

    def test_long_structured_lists_are_bounded_in_overview_and_lossless_in_detail(self) -> None:
        items = tuple(f"service-{i}" for i in range(20))
        evidence = FindingPresentation(
            identity=("resource",),
            title="Shared resource",
            category="sharing",
            entities=(ReportEntity("Services", ", ".join(items), items),),
        )
        report = AnalysisReport(
            (
                ValidationResult(
                    validator_name="Resource",
                    violations=(replace(finding(("resource",)), presentation=evidence),),
                ),
            )
        )
        output = rendered(report, ReportView.OVERVIEW)
        self.assertIn("Services: 20 entries", output)
        self.assertNotIn("    - service-", output)
        self.assertIn("--view detailed", output)
        self.assertEqual(rendered(report, ReportView.DETAILED).count("    - service-"), 20)

    def test_presentation_does_not_change_finding_equality_or_hash(self) -> None:
        original = finding(("a",))
        self.assertEqual(original, replace(original, presentation=None))
        self.assertEqual(hash(original), hash(replace(original, presentation=None)))

    def test_scan_chooses_views_and_rejects_retired_debug_alias(self) -> None:
        with TemporaryDirectory() as directory:
            for view in ReportView:
                args = parser().parse_args(
                    ["run", "--target", directory, "--output", "/tmp/report", "--view", view.value]
                )
                self.assertIs(args.view, view)
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
                parser().parse_args(
                    ["run", "--target", directory, "--output", "/tmp/report", "--debug"]
                )
            self.assertEqual(error.exception.code, 2)

    def test_conditional_rest_alternatives_group_only_the_same_source_call_site(self):
        import asyncio

        from orchestrator.core.application import ContractDocument
        from orchestrator.core.communication.http import RestExtraction, RestOperation
        from orchestrator.logical_analysis.contracts.rest_compatibility import (
            RestCompatibilityValidator,
        )
        from orchestrator.reporting.explanations import explain
        from tests.support.models import application_model

        calls = tuple(
            RestOperation(
                "consumer",
                producer,
                "Client.java",
                8,
                "POST",
                "/items/{id}",
                column=column,
                path_uncertain=True,
            )
            for producer, column in (("first", 3), ("second", 3), ("first", 30))
        )
        model = application_model(
            rest=RestExtraction(calls),
            contracts=tuple(
                ContractDocument.from_schema(
                    producer,
                    {
                        "openapi": "3.0.3",
                        "info": {"title": producer, "version": "1"},
                        "paths": {
                            "/items/{id}": {"delete": {"responses": {"200": {"description": "OK"}}}}
                        },
                    },
                )
                for producer in ("first", "second")
            ),
        )
        result = asyncio.run(RestCompatibilityValidator().validate(model))
        self.assertEqual(len(result.warnings), 3)
        analysis = AnalysisReport((result,))
        detailed = issue_groups(analysis)
        overview = issue_groups(analysis, overview=True)
        self.assertEqual(len(overview), 2)
        self.assertEqual(sum(len(group.findings) for group in overview), 3)
        self.assertEqual(
            {f.presentation.identity for g in overview for f in g.findings},
            {f.presentation.identity for g in detailed for f in g.findings},
        )
        grouped = next(g for g in overview if len(g.findings) == 2)
        self.assertIn("one source call site", explain(grouped).uncertainty)
        self.assertIn("alternatives", explain(grouped).review)
