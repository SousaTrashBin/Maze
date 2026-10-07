"""Labels and coverage must not turn missing evidence into clean results."""

import json
import tempfile
import unittest
from itertools import permutations
from pathlib import Path

from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.models import Severity, ValidationResult, Violation
from orchestrator.evaluation.manifest import (
    Detector,
    ExpectedCoverage,
    ExpectedFinding,
    LabeledCase,
    load_manifest,
)
from orchestrator.evaluation.results import count_case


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
                            schema_version=2,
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
