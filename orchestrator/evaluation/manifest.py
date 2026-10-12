"""Typed, validated expectations for hand-authored static regression datasets."""

import hashlib
import json
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from orchestrator.core.coverage import CoverageReason
from orchestrator.core.models import Severity
from orchestrator.core.rules import is_rule_id
from orchestrator.core.services import discover_services, owner


class Detector(StrEnum):
    PROVIDER_DRIFT = "provider_spec_drift"
    MICROFRESHENER_WOBBLY = "microfreshener-wobbly"
    REST = "rest"
    LEGACY_GRPC = "grpc"
    CYCLE = "cycle"
    SHARED_DATABASE = "shared_database"


@dataclass(frozen=True, slots=True)
class ExpectedFinding:
    issue: str | None = None
    rule_id: str | None = None
    severity: Severity | None = None
    file: str | None = None


@dataclass(frozen=True, slots=True)
class ExpectedCoverage:
    reason: CoverageReason
    file: str


@dataclass(frozen=True, slots=True, order=True)
class ExpectedDependency:
    source: str
    destination: str


@dataclass(frozen=True, slots=True, order=True)
class ExpectedUnresolved:
    source: str
    file: str
    line: int


@dataclass(frozen=True, slots=True)
class LabeledCase:
    id: str
    target: Path
    detector: Detector
    findings: tuple[ExpectedFinding, ...]
    coverage: tuple[ExpectedCoverage, ...]
    rationale: str
    frameworks: tuple[str, ...]
    generation_manifest: str | None = None
    deployment_context: str | None = None
    dependencies: tuple[ExpectedDependency, ...] | None = None
    unresolved: tuple[ExpectedUnresolved, ...] | None = None


@dataclass(frozen=True, slots=True)
class Dataset:
    manifest_fingerprint: str
    provenance: str
    cases: tuple[LabeledCase, ...]


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def load_manifest(path: Path) -> Dataset:
    """Parse JSON only at the boundary; validate all labels before running tools."""
    raw = path.read_bytes()
    value: Any = json.loads(raw)
    if not isinstance(value, dict) or type(value.get("schema_version")) is not int:
        raise ValueError("A versioned evaluation manifest is required")
    version = value["schema_version"]
    rows = value.get("cases")
    if version not in {1, 2, 3, 4} or not isinstance(rows, list) or not rows:
        raise ValueError("A supported non-empty evaluation manifest is required")
    provenance = _text(value.get("label_provenance"), "label_provenance")
    cases = []
    identifiers = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Evaluation cases must be objects")
        identifier = _text(row.get("id"), "case id")
        if identifier in identifiers:
            raise ValueError(f"Duplicate case id: {identifier}")
        identifiers.add(identifier)
        relative = Path(_text(row.get("target"), "case target"))
        target = (path.parent / relative).resolve()
        if (
            relative.is_absolute()
            or not target.is_relative_to(path.parent.resolve())
            or not target.is_dir()
        ):
            raise ValueError("Evaluation target must be inside the dataset")
        detector = Detector(_text(row.get("detector"), "detector"))
        findings: list[ExpectedFinding] = []
        if version == 1:
            issues = row.get("expected_issues")
            if not isinstance(issues, list):
                raise ValueError("expected_issues must be a list")
            findings.extend(
                ExpectedFinding(issue=_text(issue, "expected issue")) for issue in issues
            )
            rationale = "Legacy hand-authored exact-message regression."
            frameworks: tuple[str, ...] = ()
        else:
            rationale = _text(row.get("rationale"), "case rationale")
            framework_rows = row.get("frameworks")
            if not isinstance(framework_rows, list) or not framework_rows:
                raise ValueError("frameworks must be a non-empty list")
            frameworks = tuple(_text(f, "framework") for f in framework_rows)
            expected = row.get("expected_findings")
            if not isinstance(expected, list):
                raise ValueError("expected_findings must be a list")
            for item in expected:
                if not isinstance(item, dict):
                    raise ValueError("Expected findings must be objects")
                issue = _text(item["issue"], "expected issue") if "issue" in item else None
                rule = _text(item["rule_id"], "expected rule_id") if "rule_id" in item else None
                if rule is not None and not is_rule_id(rule):
                    raise ValueError(
                        "Expected finding rule_id must use maze:<rule-key>; update legacy labels"
                    )
                if issue is None and rule is None:
                    raise ValueError("Expected findings require issue or rule_id")
                findings.append(
                    ExpectedFinding(
                        issue,
                        rule,
                        Severity(_text(item.get("severity"), "severity")),
                        _text(item.get("file"), "finding file"),
                    )
                )
        coverage_rows = row.get("expected_coverage", [])
        if not isinstance(coverage_rows, list):
            raise ValueError("expected_coverage must be a list")
        coverage = []
        for item in coverage_rows:
            if not isinstance(item, dict):
                raise ValueError("Expected coverage must be objects")
            coverage.append(
                ExpectedCoverage(
                    CoverageReason(_text(item.get("reason"), "coverage reason")),
                    _text(item.get("file"), "coverage file"),
                )
            )
        dependencies = unresolved = None
        if version == 4:
            dependencies, unresolved = _topology_labels(target, row)
        cases.append(
            LabeledCase(
                identifier,
                target,
                detector,
                tuple(findings),
                tuple(coverage),
                rationale,
                frameworks,
                _input(target, row.get("generation_manifest")) if version >= 3 else None,
                _input(target, row.get("deployment_context")) if version >= 3 else None,
                dependencies,
                unresolved,
            )
        )
    return Dataset(hashlib.sha256(raw).hexdigest(), provenance, tuple(cases))


def _input(target: Path, value: Any) -> str | None:
    if value is None:
        return None
    relative = Path(_text(value, "preparation input"))
    path = target / relative
    if (
        relative.is_absolute()
        or ".." in relative.parts
        or not path.resolve().is_relative_to(target)
        or not path.is_file()
        or path.suffix != ".json"
        or any(p.is_symlink() for p in (path, *path.parents))
    ):
        raise ValueError("Preparation input must be an existing case-local JSON file")
    return relative.as_posix()


def _topology_labels(
    target: Path, row: dict[str, Any]
) -> tuple[tuple[ExpectedDependency, ...], tuple[ExpectedUnresolved, ...]]:
    services = discover_services(target)
    names = {s.name for s in services}
    edges = row.get("expected_dependencies")
    unknown = row.get("expected_unresolved")
    if not isinstance(edges, list) or not isinstance(unknown, list):
        raise ValueError("Schema 4 requires expected_dependencies and expected_unresolved lists")
    dependencies = []
    unresolved = []
    for value in edges:
        if not isinstance(value, dict) or set(value) != {"source", "destination"}:
            raise ValueError("Dependency labels require source and destination only")
        source = _text(value["source"], "dependency source")
        destination = _text(value["destination"], "dependency destination")
        if source not in names or destination not in names:
            raise ValueError("Dependency labels must name discovered services")
        dependencies.append(ExpectedDependency(source, destination))
    for value in unknown:
        if not isinstance(value, dict) or set(value) != {"source", "file", "line"}:
            raise ValueError("Unresolved labels require source, file and line only")
        source = _text(value["source"], "unresolved source")
        relative = Path(_text(value["file"], "unresolved file"))
        line = value["line"]
        file = target / relative
        if (
            source not in names
            or relative.is_absolute()
            or ".." in relative.parts
            or not file.resolve().is_relative_to(target)
            or not file.is_file()
            or file.suffix != ".java"
            or any(p.is_symlink() for p in (file, *file.parents))
            or type(line) is not int
            or line < 1
            or line > len(file.read_text().splitlines())
            or owner(relative.as_posix(), services) != source
        ):
            raise ValueError("Unresolved label must identify an owned source location")
        unresolved.append(ExpectedUnresolved(source, relative.as_posix(), line))
    if len(set(dependencies)) != len(dependencies) or len(set(unresolved)) != len(unresolved):
        raise ValueError("Duplicate topology labels")
    return tuple(sorted(dependencies)), tuple(sorted(unresolved))
