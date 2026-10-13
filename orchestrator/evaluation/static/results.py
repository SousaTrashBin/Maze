"""Static regression evidence, kept separate from runtime accuracy claims."""

from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from orchestrator.core.results import ValidationResult, Violation
from orchestrator.evaluation.static.manifest import ExpectedCoverage, ExpectedFinding, LabeledCase


@dataclass(frozen=True, slots=True)
class Counts:
    true_positive: int = 0
    false_positive: int = 0
    false_negative: int = 0
    true_negative_cases: int = 0
    unevaluated_cases: int = 0
    incomplete_cases: int = 0
    unexpected_coverage: int = 0
    missing_coverage: int = 0

    def __add__(self, other: "Counts") -> "Counts":
        return Counts(
            *(getattr(self, name) + getattr(other, name) for name in self.__dataclass_fields__)
        )

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


def relative_location(file: str, target: Path) -> str:
    path = Path(file)
    if path.is_absolute() and path.is_relative_to(target):
        return path.relative_to(target).as_posix()
    return file


def matches(expected: ExpectedFinding, actual: Violation, target: Path) -> bool:
    return (
        (expected.issue is None or expected.issue == actual.issue)
        and (expected.rule_id is None or expected.rule_id == actual.rule_id)
        and (expected.severity is None or expected.severity is actual.severity)
        and (expected.file is None or expected.file == relative_location(actual.file, target))
    )


@dataclass(frozen=True, slots=True)
class CaseResult:
    case: LabeledCase
    result: ValidationResult
    source_fingerprint: str
    elapsed_seconds: float
    counts: Counts

    def to_dict(self) -> dict[str, Any]:
        findings = []
        for finding in self.result.violations:
            findings.append(
                finding.to_dict() | {"file": relative_location(finding.file, self.case.target)}
            )
        coverage = [
            c.to_dict() | {"file": relative_location(c.file, self.case.target)}
            for c in self.result.coverage
        ]
        return {
            "id": self.case.id,
            "source_fingerprint": self.source_fingerprint,
            "detector": self.case.detector.value,
            "frameworks": list(self.case.frameworks),
            "rationale": self.case.rationale,
            "counts": self.counts.to_dict(),
            "elapsed_seconds": self.elapsed_seconds,
            "status": self.result.status.value,
            "actual_issues": [v.issue for v in self.result.violations],
            "actual_findings": findings,
            "coverage": coverage,
            "notes": list(self.result.notes),
            "failure_reason": self.result.failure_reason,
            "skipped_reason": self.result.skipped_reason,
        }


def _maximum_matching_count(
    expected: tuple[ExpectedFinding, ...], actual: tuple[Violation, ...], target: Path
) -> int:
    """Find maximum one-to-one label matches using alternating augmenting paths."""
    candidates = [
        tuple(i for i, finding in enumerate(actual) if matches(label, finding, target))
        for label in expected
    ]
    by_actual: dict[int, int] = {}
    by_expected: dict[int, int] = {}
    for root in range(len(expected)):
        pending = deque([root])
        parents: dict[int, int] = {}
        augmented = False
        while pending and not augmented:
            label_index = pending.popleft()
            for actual_index in candidates[label_index]:
                if actual_index in parents:
                    continue
                parents[actual_index] = label_index
                owner = by_actual.get(actual_index)
                if owner is not None:
                    pending.append(owner)
                    continue
                # Reassign earlier broad matches to free a finding for this label.
                current: int | None = actual_index
                while current is not None:
                    label_index = parents[current]
                    previous = by_expected.get(label_index)
                    by_actual[current] = label_index
                    by_expected[label_index] = current
                    current = previous
                augmented = True
                break
    return len(by_actual)


def count_case(case: LabeledCase, result: ValidationResult) -> Counts:
    # Tool failure is not evidence that a smell was missed or absent.
    if result.failure_reason is not None or result.skipped_reason is not None:
        return Counts(unevaluated_cases=1, incomplete_cases=int(result.failure_reason is not None))
    matched = _maximum_matching_count(case.findings, result.violations, case.target)
    coverage = [
        ExpectedCoverage(c.reason, relative_location(c.file, case.target)) for c in result.coverage
    ]
    missing = 0
    for coverage_expectation in case.coverage:
        if coverage_expectation in coverage:
            coverage.remove(coverage_expectation)
        else:
            missing += 1
    return Counts(
        true_positive=matched,
        false_positive=len(result.violations) - matched,
        false_negative=len(case.findings) - matched,
        true_negative_cases=int(
            not case.findings
            and not case.coverage
            and not result.violations
            and not result.coverage
        ),
        unevaluated_cases=int(bool(result.coverage)),
        unexpected_coverage=len(coverage),
        missing_coverage=missing,
    )
