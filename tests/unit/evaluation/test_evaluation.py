"""Labels and coverage must not turn missing evidence into clean results."""

import json
import shutil
import tempfile
import unittest
from itertools import permutations
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.tooling.errors import ScanError
from orchestrator.evaluation.static.comparison import compare
from orchestrator.evaluation.static.manifest import (
    Detector,
    ExpectedCoverage,
    ExpectedFinding,
    LabeledCase,
    load_manifest,
)
from orchestrator.evaluation.static.results import count_case
from tests.support.paths import PROJECT_ROOT


class EvaluationTests(unittest.TestCase):
    def test_rule_matching_is_portable_and_preserves_duplicate_cardinality(self) -> None:
        target = Path("/dataset")
        expected = ExpectedFinding(rule_id="rule", severity=Severity.ERROR, file="Client.java")
        case = LabeledCase(
            "case", target, Detector.REST, (expected, expected), (), "Known mutation", ("spring",)
        )
        finding = Violation(
            severity=Severity.ERROR,
            file="/dataset/Client.java",
            line_number=1,
            line_content="",
            issue="Changed human wording",
            rule_id="rule",
        )
        counts = count_case(
            case, ValidationResult(validator_name="Detector", violations=(finding,))
        )
        self.assertEqual(counts.true_positive, 1)
        self.assertEqual(counts.false_negative, 1)
        self.assertEqual(counts.false_positive, 0)

    def test_overlapping_labels_match_independently_of_finding_and_label_order(self):
        target = Path("/dataset")
        broad = ExpectedFinding(rule_id="rule", severity=Severity.ERROR, file="Client.java")
        specific = ExpectedFinding(
            issue="Specific issue", rule_id="rule", severity=Severity.ERROR, file="Client.java"
        )
        findings = tuple(
            Violation(
                severity=Severity.ERROR,
                file="/dataset/Client.java",
                line_number=1,
                line_content="",
                issue=issue,
                rule_id="rule",
            )
            for issue in ("Specific issue", "Other issue")
        )
        for labels in permutations((broad, specific)):
            case = LabeledCase(
                "case", target, Detector.REST, labels, (), "Overlapping labels", ("spring",)
            )
            for actual in permutations(findings):
                with self.subTest(labels=labels, actual=actual):
                    counts = count_case(
                        case, ValidationResult(validator_name="Detector", violations=actual)
                    )
                    self.assertEqual(counts.true_positive, 2)
                    self.assertEqual(counts.false_positive, 0)
                    self.assertEqual(counts.false_negative, 0)
            # A single finding cannot satisfy both labels.
            counts = count_case(
                case, ValidationResult(validator_name="Detector", violations=(findings[0],))
            )
            self.assertEqual(counts.true_positive, 1)
            self.assertEqual(counts.false_negative, 1)

    def test_expected_coverage_is_not_clean_and_scanner_failure_is_not_a_false_negative(
        self,
    ) -> None:
        target = Path("/dataset")
        gap = CoverageIssue(
            CoverageReason.UNKNOWN_SCHEMA, "/dataset/Client.java", 2, "Unknown shape"
        )
        case = LabeledCase(
            "case",
            target,
            Detector.REST,
            (),
            (ExpectedCoverage(gap.reason, "Client.java"),),
            "Unsupported shape",
            ("quarkus",),
        )
        counts = count_case(case, ValidationResult(validator_name="Detector", coverage=(gap,)))
        self.assertEqual(counts.true_negative_cases, 0)
        self.assertEqual(counts.unevaluated_cases, 1)
        self.assertEqual(counts.unexpected_coverage, 0)
        self.assertEqual(counts.missing_coverage, 0)
        missing = count_case(case, ValidationResult(validator_name="Detector"))
        self.assertEqual(missing.missing_coverage, 1)
        self.assertEqual(missing.true_negative_cases, 0)
        failed = count_case(
            case, ValidationResult(validator_name="Detector", failure_reason="Scanner unavailable")
        )
        self.assertEqual(failed.incomplete_cases, 1)
        self.assertEqual(failed.true_negative_cases, 0)
        self.assertEqual(failed.false_negative, 0)

    def test_manifest_rejects_duplicate_ids_and_escaping_targets(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "source").mkdir()
            manifest = root / "manifest.json"
            row = dict(
                id="case",
                target="source",
                detector="rest",
                frameworks=["spring"],
                rationale="Known source condition",
                expected_findings=[],
            )

            def save(rows):
                manifest.write_text(
                    json.dumps(
                        dict(
                            schema_version=3,
                            label_provenance="Hand-authored source labels",
                            cases=rows,
                        )
                    )
                )

            save([row, row])
            with self.assertRaisesRegex(ValueError, "Duplicate case id"):
                load_manifest(manifest)
            save([row | {"target": ".."}])
            with self.assertRaisesRegex(ValueError, "inside the dataset"):
                load_manifest(manifest)
            save([row | {"expected_findings": [{}]}])
            with self.assertRaisesRegex(ValueError, "require issue or rule_id"):
                load_manifest(manifest)

    def test_retired_manifest_versions_are_rejected_before_scanning(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "manifest.json"
            for version in (1, 2):
                with self.subTest(version=version):
                    path.write_text(json.dumps({"schema_version": version, "cases": [{}]}))
                    with self.assertRaisesRegex(ValueError, "migrate to schema 3"):
                        load_manifest(path)

    def test_preparation_inputs_cannot_escape_the_case_or_use_symlinks(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            source = root / "source"
            source.mkdir()
            (source / "context.json").write_text("{}")
            (source / "alias.json").symlink_to(source / "context.json")
            manifest = root / "manifest.json"
            row = dict(
                id="case",
                target="source",
                detector="rest",
                frameworks=["spring"],
                rationale="Known input",
                expected_findings=[],
            )
            for field in ("generation_manifest", "deployment_context"):
                for value in (
                    "../source/context.json",
                    str(source / "context.json"),
                    "alias.json",
                    "missing.json",
                ):
                    with self.subTest(field=field, value=value):
                        manifest.write_text(
                            json.dumps(
                                dict(
                                    schema_version=3,
                                    label_provenance="Source labels",
                                    cases=[row | {field: value}],
                                )
                            )
                        )
                        with self.assertRaisesRegex(ValueError, "case-local JSON"):
                            load_manifest(manifest)
            manifest.write_text(
                json.dumps(
                    dict(
                        schema_version=3,
                        label_provenance="Source labels",
                        cases=[row | {"deployment_context": "context.json"}],
                    )
                )
            )
            self.assertEqual(load_manifest(manifest).cases[0].deployment_context, "context.json")


class IntegrationComparisonFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_source_changes_between_variants_abort_the_comparison(self):
        fixture = PROJECT_ROOT / "tests/fixtures/labeled/integrations"
        labels = json.loads((fixture / "manifest.json").read_text())
        cases = labels["cases"][:2]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for case in cases:
                shutil.copytree(fixture / case["target"], root / "corpus" / case["target"])
            manifest = root / "corpus/manifest.json"
            manifest.write_text(json.dumps(labels | {"cases": cases}))
            calls = 0

            async def unavailable(*args, **kwargs):
                nonlocal calls
                calls += 1
                if calls == 2:
                    (root / "corpus" / cases[0]["target"] / "mutation.txt").write_text("changed")
                raise ScanError("Engine unavailable")

            with patch(
                "orchestrator.evaluation.static.comparison.prepare", side_effect=unavailable
            ):
                with self.assertRaisesRegex(ValueError, "source changed"):
                    await compare(manifest, root / "result.json")

    async def test_preparation_failure_is_unevaluated_and_never_a_false_negative(self):
        fixture = PROJECT_ROOT / "tests/fixtures/labeled/integrations"
        labels = json.loads((fixture / "manifest.json").read_text())
        case = next(c for c in labels["cases"] if c["id"] == "spring-stale-broken")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            shutil.copytree(fixture / case["target"], root / "corpus" / case["target"])
            manifest = root / "corpus/manifest.json"
            manifest.write_text(json.dumps(labels | {"cases": [case]}))
            with patch(
                "orchestrator.evaluation.static.comparison.prepare",
                side_effect=ScanError("Engine unavailable"),
            ):
                result = await compare(manifest, root / "result.json")
            for variant in result["variants"]:
                self.assertEqual(variant["counts"]["incomplete_cases"], 1)
                self.assertEqual(variant["counts"]["false_negative"], 0)
                self.assertEqual(variant["counts"]["true_negative_cases"], 0)
                self.assertIsNone(variant["precision"])
                self.assertIsNone(variant["analysis_seconds"])
                row = variant["cases"][0]
                self.assertIn("Engine unavailable", row["failure_reason"])
                self.assertIsNone(row["preparation_fingerprint"])
