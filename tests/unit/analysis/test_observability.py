"""Informational declarations remain visible and leave ordinary CI decisions unchanged."""

import unittest
from dataclasses import replace
from io import StringIO

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.observability import (
    ObservabilityDeclaration,
    ObservabilityInventory,
    ObservabilityKind,
)
from orchestrator.core.results import AnalysisReport, Severity
from orchestrator.logical_analysis.infrastructure.observability import (
    ObservabilityDeclarationValidator,
)
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.models import Pillar
from orchestrator.pipeline.policy import DecisionPolicy
from orchestrator.reporting.markdown import MarkdownReporter
from orchestrator.reporting.terminal import TextReporter
from tests.support.models import application_model


class ObservabilityValidatorTests(unittest.IsolatedAsyncioTestCase):
    async def test_info_visible_in_default_reports_and_non_gating(self):
        model = application_model(
            observability=ObservabilityInventory(
                (
                    ObservabilityDeclaration(
                        ObservabilityKind.LOG_FILE,
                        "api",
                        "api/application.properties",
                        2,
                        "logging.file",
                    ),
                )
            ),
            source_files={
                "api/application.properties": "# config\nlogging.file=/var/log/api.log\n"
            },
        )
        result = await ObservabilityDeclarationValidator().validate(model)
        self.assertEqual([v.severity for v in result.violations], [Severity.INFO])
        self.assertFalse(result.warnings)
        self.assertFalse(result.errors)
        self.assertFalse(result.coverage)
        output = StringIO()
        TextReporter(width=160).render(AnalysisReport((result,)), stream=output)
        for rendered in (output.getvalue(), MarkdownReporter().render(AnalysisReport((result,)))):
            self.assertIn("file logging declared", rendered)
            self.assertIn("api/application.properties", rendered)
            self.assertIn("unverified", rendered)
        reports = tuple([await analyze(model, pillar) for pillar in Pillar])
        self.assertTrue(DecisionPolicy().evaluate(reports).allowed)
        logical = reports[0]
        clean = replace(
            logical,
            analysis=replace(
                logical.analysis,
                results=tuple(
                    replace(item, coverage=(), skipped_reason=None)
                    for item in logical.analysis.results
                ),
            ),
        )
        strict = DecisionPolicy(require_complete_coverage=True)
        self.assertTrue(strict.evaluate((clean, *reports[1:])).allowed)
        gap = CoverageIssue(
            CoverageReason.UNSUPPORTED, "prometheus.yml", 1, "Malformed scrape declaration"
        )
        model = replace(model, observability=replace(model.observability, coverage=(gap,)))
        unknown = await ObservabilityDeclarationValidator().validate(model)
        self.assertEqual(unknown.coverage, (gap,))
        gapped = replace(
            clean,
            analysis=replace(
                clean.analysis,
                results=tuple(
                    unknown if item.check_id is LogicalCheckId.OBSERVABILITY_DECLARATIONS else item
                    for item in clean.analysis.results
                ),
            ),
        )
        self.assertTrue(DecisionPolicy().evaluate((gapped, *reports[1:])).allowed)
        self.assertFalse(strict.evaluate((gapped, *reports[1:])).allowed)
