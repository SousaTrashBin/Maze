"""Decisions are independent of GitHub and reject missing or inconsistent reports."""

from collections.abc import Mapping, Sequence
from typing import Any

from orchestrator.core.analysis.checks import LogicalCheckId, required_check_ids
from orchestrator.core.analysis.settings import LogicalAnalysisSettings
from orchestrator.core.results import (
    AnalysisReport,
    AnalysisStatus,
    LogicalScope,
    Severity,
    ValidationResult,
    Violation,
)
from orchestrator.core.rules import is_rule_id
from orchestrator.pipeline.models import (
    PILLAR_REPORT_SCHEMA_VERSION,
    GateDecision,
    Pillar,
    PillarStatus,
)


def _verify_check_inventory(report: Mapping[str, Any]) -> None:
    try:
        declared_scope = report.get("logical_scope")
        if not isinstance(declared_scope, str):
            raise ValueError("Logical scope must be a string")
        scope = LogicalScope(declared_scope)
    except (ValueError, TypeError) as exc:
        raise ValueError(
            "Missing or obsolete logical scope; regenerate the core analysis report"
        ) from exc
    results = report.get("results")
    if not isinstance(results, list):
        raise ValueError("Logical results must be a list")
    observed: list[LogicalCheckId] = []
    for result in results:
        if not isinstance(result, Mapping) or not isinstance(result.get("check_id"), str):
            raise ValueError("Missing logical check ID; regenerate analysis reports")
        try:
            observed.append(LogicalCheckId(result["check_id"]))
        except ValueError as exc:
            raise ValueError(f"Unknown logical check ID: {result['check_id']}") from exc
    duplicates = sorted({check for check in observed if observed.count(check) > 1})
    if duplicates:
        raise ValueError("Duplicate logical checks: " + ", ".join(duplicates))
    expected = required_check_ids(scope)
    missing, unexpected = expected - set(observed), set(observed) - expected
    if missing or unexpected:
        details = []
        if missing:
            details.append("missing " + ", ".join(sorted(missing)))
        if unexpected:
            details.append("unexpected " + ", ".join(sorted(unexpected)))
        raise ValueError("Logical check inventory differs from scope: " + "; ".join(details))


def _verify_logical_evidence(report: Mapping[str, Any]) -> None:
    """Derive imported summaries using the same domain rules as native reports."""
    parsed = []
    for row in report["results"]:
        findings = row.get("violations")
        coverage = row.get("coverage")
        if not isinstance(findings, list) or not isinstance(coverage, list):
            raise ValueError("Logical findings and coverage must be lists")
        violations = []
        for finding in findings:
            if (
                not isinstance(finding, Mapping)
                or not all(
                    isinstance(finding.get(k), str)
                    for k in ("file", "line_content", "issue", "severity")
                )
                or not finding["file"].strip()
                or not finding["issue"].strip()
                or type(finding.get("line_number")) is not int
                or not is_rule_id(finding.get("rule_id"))
            ):
                raise ValueError("Malformed imported logical finding")
            violations.append(
                Violation(
                    severity=Severity(finding["severity"]),
                    file=finding["file"],
                    line_number=finding["line_number"],
                    line_content=finding["line_content"],
                    issue=finding["issue"],
                    rule_id=finding["rule_id"],
                )
            )
        for key in ("skipped_reason", "failure_reason"):
            value = row.get(key)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError("Logical skip/failure reasons must be nonempty strings")
        if not isinstance(row.get("validator_name"), str) or not row["validator_name"].strip():
            raise ValueError("Logical validator name must be a nonempty string")
        result = ValidationResult(
            validator_name=row["validator_name"],
            check_id=row["check_id"],
            violations=tuple(violations),
            skipped_reason=row.get("skipped_reason"),
            failure_reason=row.get("failure_reason"),
        )
        if (
            type(row.get("violations_count")) is not int
            or row["violations_count"] != result.violations_count
        ):
            raise ValueError("Logical finding count contradicts imported findings")
        if row.get("status") != result.status.value:
            raise ValueError("Logical check status contradicts imported findings/reasons")
        parsed.append(result)
    analysis = AnalysisReport(tuple(parsed))
    for key, count in (("errors", analysis.error_count), ("warnings", analysis.warning_count)):
        if type(report.get(key)) is not int or report[key] != count:
            raise ValueError("Logical summary counts contradict imported findings/reasons")
    status = (
        PillarStatus.INCOMPLETE
        if any(r.status is AnalysisStatus.INCOMPLETE for r in parsed)
        else PillarStatus.FAILED
        if analysis.exit_code
        else PillarStatus.PASSED
    )
    if report["status"] != status.value:
        raise ValueError("Logical pillar status contradicts imported findings/reasons")
    complete = not any(
        r["coverage"] or r.get("skipped_reason") is not None or r.get("failure_reason") is not None
        for r in report["results"]
    )
    if type(report.get("coverage_complete")) is not bool or report["coverage_complete"] != complete:
        raise ValueError("Coverage flag contradicts logical results")


class DecisionPolicy:
    def __init__(
        self,
        required: frozenset[Pillar] = frozenset({Pillar.LOGICAL}),
        *,
        require_complete_coverage: bool = False,
        expected_settings: LogicalAnalysisSettings | None = None,
    ) -> None:
        self.expected_settings = expected_settings or LogicalAnalysisSettings()
        self.required = required
        self.require_complete_coverage = require_complete_coverage

    def evaluate(
        self,
        reports: Sequence[Mapping[str, Any]],
        expected: Mapping[str, str],
        jobs: Mapping[str, str] | None = None,
    ) -> GateDecision:
        reasons = [
            f"{job}: {status}" for job, status in (jobs or {}).items() if status != "success"
        ]
        coverage = set(Pillar)
        if not expected:
            reasons.append("No expected samples supplied")
        indexed: dict[tuple[str, Pillar], Mapping[str, Any]] = {}
        for report in reports:
            pillar: Pillar | None = None
            try:
                sample, pillar = report["sample"], Pillar(report["pillar"])
                status = PillarStatus(report["status"])
                if report.get("schema_version") != PILLAR_REPORT_SCHEMA_VERSION:
                    raise ValueError(
                        "Unsupported pillar report schema; regenerate analysis reports"
                    )
                if sample not in expected:
                    raise ValueError("Unexpected sample")
                if report.get("source_revision") != expected[sample]:
                    raise ValueError("Source revision differs from scan plan")
                if any(
                    not isinstance(report.get(key), str) or not report[key]
                    for key in ("source_fingerprint", "rule_fingerprint")
                ):
                    raise ValueError("Missing or invalid extraction fingerprints")
                if report.get("baseline_fingerprint") is not None and not isinstance(
                    report["baseline_fingerprint"], str
                ):
                    raise ValueError("Invalid baseline fingerprint")
                affected = report.get("affected_services")
                preparation = report.get("preparation_fingerprint")
                if preparation is not None and (
                    not isinstance(preparation, str) or not preparation
                ):
                    raise ValueError("Invalid preparation fingerprint")
                context_name = report.get("deployment_context_name")
                context_fingerprint = report.get("deployment_context_fingerprint")
                if (context_name is None) != (context_fingerprint is None) or (
                    context_name is not None
                    and (
                        not isinstance(context_name, str)
                        or not context_name
                        or not isinstance(context_fingerprint, str)
                        or len(context_fingerprint) != 64
                        or any(c not in "0123456789abcdef" for c in context_fingerprint)
                        or preparation is None
                    )
                ):
                    raise ValueError("Invalid deployment context identity")
                if not isinstance(affected, list) or not all(isinstance(s, str) for s in affected):
                    raise ValueError("Invalid affected-service scope")
                if status is PillarStatus.NOT_IMPLEMENTED and (
                    report.get("metrics") is not None
                    or report.get("results") != []
                    or report.get("errors") is not None
                    or report.get("warnings") is not None
                    or report.get("coverage_complete") is not False
                ):
                    raise ValueError("Unavailable analyzer must not invent metrics or results")
                if pillar is Pillar.LOGICAL and status is not PillarStatus.NOT_IMPLEMENTED:
                    settings = LogicalAnalysisSettings.from_dict(report.get("analysis_settings"))
                    if report.get("settings_fingerprint") != settings.fingerprint:
                        raise ValueError(
                            "Analysis settings fingerprint differs from recorded settings"
                        )
                    if report.get("logical_scope") != settings.scope.value:
                        raise ValueError("Logical scope contradicts recorded analysis settings")
                    if settings != self.expected_settings:
                        raise ValueError(
                            "Analysis settings differ from scan plan: "
                            f"expected {self.expected_settings.to_dict()}, recorded {settings.to_dict()}"
                        )
                    _verify_check_inventory(report)
                    _verify_logical_evidence(report)
                elif (
                    report.get("analysis_settings") is not None
                    or report.get("settings_fingerprint") is not None
                ):
                    raise ValueError(
                        "Unavailable or non-logical analyzer must not claim logical settings"
                    )
                key = sample, pillar
                if key in indexed:
                    raise ValueError("Duplicate pillar report")
                indexed[key] = report
                if status is not PillarStatus.PASSED:
                    coverage.discard(pillar)
                    if status is not PillarStatus.NOT_IMPLEMENTED or pillar in self.required:
                        reasons.append(f"{sample}/{pillar}: {status}")
                elif pillar is Pillar.LOGICAL:
                    if (
                        self.require_complete_coverage
                        and report.get("coverage_complete") is not True
                    ):
                        reasons.append(f"{sample}/{pillar}: static coverage is partial")

            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                if pillar is not None:
                    coverage.discard(pillar)
                reasons.append(f"Invalid report: {exc}")
        for sample in expected:
            fingerprints = set()
            for pillar in Pillar:
                pillar_report = indexed.get((sample, pillar))
                if pillar_report is None:
                    coverage.discard(pillar)
                    reasons.append(f"Missing report: {sample}/{pillar}")
                else:
                    fingerprints.add(
                        (
                            pillar_report["source_fingerprint"],
                            pillar_report["rule_fingerprint"],
                            pillar_report.get("baseline_fingerprint"),
                            pillar_report.get("preparation_fingerprint"),
                            pillar_report.get("deployment_context_name"),
                            pillar_report.get("deployment_context_fingerprint"),
                            tuple(pillar_report["affected_services"]),
                        )
                    )
            if len(fingerprints) > 1:
                reasons.append(f"{sample}: pillars used different preparations")
        return GateDecision(not reasons, tuple(p for p in Pillar if p in coverage), tuple(reasons))
