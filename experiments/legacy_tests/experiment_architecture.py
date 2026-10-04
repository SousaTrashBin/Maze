"""Domain contracts and orchestration behavior introduced by the refactor."""

import asyncio
import io
import json
import tempfile
import unittest
from contextlib import ExitStack
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import AsyncMock, patch

from orchestrator.cli.arguments import parse_options
from orchestrator.cli.options import AnalysisGroup, AnalysisOptions
from orchestrator.cli.registry import build_validators
from orchestrator.cli.reporting import TextReporter
from orchestrator.core.base_validator import BaseValidator, TargetPath
from orchestrator.core.models import (
    AnalysisReport,
    AnalysisStatus,
    Severity,
    ValidationResult,
    Violation,
)
from orchestrator.core.runner import run_validators
from orchestrator.core.scanner import SemgrepFinding, SemgrepScan
from orchestrator.logical_analysis.contract_analysis.grpc_schema import ProtoDeclarations


class StubValidator(BaseValidator):
    def __init__(self, outcome: ValidationResult | Exception) -> None:
        self.outcome = outcome

    @property
    def name(self) -> str:
        return "Stub"

    @property
    def description(self) -> str:
        return "Exercise the orchestration boundary."

    async def validate(self, target_dir: TargetPath) -> ValidationResult:
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def violation(severity: Severity) -> Violation:
    return Violation(
        severity=severity,
        file="Controller.java",
        line_number=3,
        line_content="source",
        issue="Example finding",
    )


class DomainTests(unittest.TestCase):
    def test_status_and_counts_are_derived(self):
        for severity, status in (
            (Severity.ERROR, AnalysisStatus.FAILED),
            (Severity.WARNING, AnalysisStatus.WARNINGS),
            (Severity.INFO, AnalysisStatus.PASSED),
        ):
            with self.subTest(severity=severity):
                result = ValidationResult(
                    validator_name="Example", violations=(violation(severity),)
                )
                self.assertEqual(result.violations_count, 1)
                self.assertIs(result.status, status)
        mixed = ValidationResult(
            validator_name="Mixed",
            violations=(violation(Severity.WARNING), violation(Severity.ERROR)),
        )
        self.assertIs(mixed.status, AnalysisStatus.FAILED)
        self.assertEqual(len(mixed.errors), 1)
        self.assertEqual(len(mixed.warnings), 1)

    def test_invalid_and_mutable_results_are_rejected(self):
        with self.assertRaises(ValueError):
            ValidationResult(
                validator_name="Invalid",
                skipped_reason="skip",
                violations=(violation(Severity.ERROR),),
            )
        with self.assertRaises(TypeError):
            Violation(
                severity="ERROR", file="source", line_number=1, line_content="", issue="invalid"
            )
        with self.assertRaises(ValueError):
            Violation(
                severity=Severity.ERROR,
                file="source",
                line_number=-1,
                line_content="",
                issue="invalid",
            )
        result = ValidationResult(validator_name="Immutable")
        with self.assertRaises(FrozenInstanceError):
            result.validator_name = "Changed"

    def test_serialization_uses_external_primitives(self):
        result = ValidationResult(validator_name="Example", violations=(violation(Severity.ERROR),))
        data = json.loads(json.dumps(result.to_dict()))
        self.assertEqual(data["status"], "FAILED")
        self.assertEqual(data["violations"][0]["severity"], "ERROR")
        self.assertEqual(data["violations_count"], 1)

    def test_report_treats_incomplete_as_failure_and_deduplicates_notes(self):
        report = AnalysisReport(
            (
                ValidationResult(validator_name="a", notes=("partial graph",)),
                ValidationResult(
                    validator_name="b", notes=("partial graph",), failure_reason="tool failed"
                ),
                ValidationResult(validator_name="c", skipped_reason="no baseline"),
            )
        )
        self.assertEqual(report.error_count, 1)
        self.assertEqual(report.notes, ("partial graph",))
        self.assertEqual(report.exit_code, 1)
        self.assertIs(report.results[1].status, AnalysisStatus.INCOMPLETE)
        self.assertIs(report.results[2].status, AnalysisStatus.SKIPPED)

    def test_reporter_shows_info_without_global_color_state(self):
        report = AnalysisReport(
            (ValidationResult(validator_name="Example", violations=(violation(Severity.INFO),)),)
        )
        plain, color = io.StringIO(), io.StringIO()
        TextReporter(use_color=True).render(report, stream=color)
        TextReporter().render(report, stream=plain)
        self.assertIn("[INFO]", plain.getvalue())
        self.assertNotIn("\033[", plain.getvalue())
        self.assertIn("\033[", color.getvalue())
        self.assertEqual(report.exit_code, 0)

    def test_semgrep_adapter_and_relative_source_location(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "Example.java"
            path.write_text("first\n  second\n")
            finding = SemgrepFinding.from_json(
                {
                    "path": str(path),
                    "start": {"line": 2},
                    "check_id": "example",
                    "extra": {"severity": "WARNING", "message": "Message"},
                }
            )
            result = finding.to_violation(relative_to=directory)
            self.assertIs(result.severity, Severity.WARNING)
            self.assertEqual(result.file, "Example.java")
            self.assertEqual(result.line_content, "second")

    def test_proto_parser_ignores_comments_and_preserves_quoted_text(self):
        declarations = ProtoDeclarations.parse('// syntax = "proto3";\n/* package fake; */\n')
        self.assertFalse(declarations.has_syntax)
        self.assertFalse(declarations.has_package)
        declarations = ProtoDeclarations.parse(
            'edition = "2023";\npackage orders;\noption java_package = "example.orders";'
        )
        self.assertTrue(declarations.has_syntax)
        self.assertTrue(declarations.has_package)
        self.assertTrue(declarations.has_java_package)

    def test_options_validate_thresholds_for_programmatic_callers(self):
        with self.assertRaises(ValueError):
            AnalysisOptions(
                target=Path("."), groups=frozenset({AnalysisGroup.GRAPH}), chain_length=1
            )
        with self.assertRaises(ValueError):
            AnalysisOptions(target=Path("."), groups=frozenset({AnalysisGroup.GRAPH}), hub_degree=0)

    def test_cli_selection_and_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            options = parse_options(
                ["--target", directory, "--graph", "--chain-length", "6", "--no-color"]
            )
            self.assertEqual(options.target, Path(directory).resolve())
            self.assertEqual(options.groups, frozenset({AnalysisGroup.GRAPH}))
            validators = build_validators(options)
            self.assertEqual(len(validators), 3)
            self.assertEqual(validators[1].chain_length, 6)
            self.assertTrue(options.no_color)


class RunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_failure_keeps_other_results_in_order(self):
        success = ValidationResult(validator_name="Healthy")
        report = await run_validators(
            (StubValidator(ValueError("failed")), StubValidator(success)), "."
        )
        self.assertIs(report.results[0].status, AnalysisStatus.INCOMPLETE)
        self.assertIs(report.results[1], success)
        self.assertEqual(report.exit_code, 1)

    async def test_cancellation_propagates(self):
        validator = StubValidator(ValidationResult(validator_name="unused"))
        with patch.object(validator, "validate", new=AsyncMock(side_effect=asyncio.CancelledError)):
            with self.assertRaises(asyncio.CancelledError):
                await run_validators((validator,), ".")

    async def test_all_registered_validators_return_typed_results(self):
        modules = (
            "orchestrator.logical_analysis.infra_analysis.hardcoded_endpoints",
            "orchestrator.logical_analysis.infra_analysis.shared_persistency",
            "orchestrator.logical_analysis.contract_analysis.api_versioning",
            "orchestrator.logical_analysis.contract_analysis.json_schema",
            "orchestrator.logical_analysis.contract_analysis.crudy_service",
            "orchestrator.logical_analysis.graph_analysis.base_graph",
        )
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            for module in modules:
                stack.enter_context(
                    patch(f"{module}.run_semgrep", new=AsyncMock(return_value=SemgrepScan(())))
                )
            options = AnalysisOptions(target=Path(directory), groups=frozenset(AnalysisGroup))
            report = await run_validators(build_validators(options), options.target)
            self.assertEqual(len(report.results), 12)
            self.assertTrue(all(isinstance(result, ValidationResult) for result in report.results))
            self.assertEqual(report.exit_code, 0)
            self.assertEqual(
                sum(result.status is AnalysisStatus.SKIPPED for result in report.results), 1
            )


if __name__ == "__main__":
    unittest.main()
