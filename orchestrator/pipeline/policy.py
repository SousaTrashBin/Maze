"""Decisions are independent of GitHub and reject missing or inconsistent reports."""

from collections.abc import Mapping, Sequence
from typing import Any

from orchestrator.core.checks import LogicalCheckId, required_check_ids
from orchestrator.core.models import LogicalScope
from orchestrator.core.settings import LogicalAnalysisSettings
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
                if not isinstance(affected, list) or not all(isinstance(s, str) for s in affected):
                    raise ValueError("Invalid affected-service scope")
                if status is PillarStatus.NOT_IMPLEMENTED and (
                    report.get("metrics") is not None
                    or report.get("results")
                    or report.get("errors") is not None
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
                    results = report.get("results")
                    if (
                        report.get("errors") != 0
                        or not isinstance(results, list)
                        or not results
                        or any(
                            r.get("status") not in {"PASSED", "WARNINGS", "SKIPPED"}
                            or r.get("failure_reason") is not None
                            or (
                                r.get("status") == "SKIPPED"
                                and (
                                    not isinstance(r.get("skipped_reason"), str)
                                    or not r["skipped_reason"].strip()
                                )
                            )
                            or (
                                r.get("status") != "SKIPPED" and r.get("skipped_reason") is not None
                            )
                            for r in results
                        )
                    ):
                        raise ValueError("Invalid or incomplete logical results")
                    complete = not any(
                        r.get("coverage")
                        or r.get("skipped_reason") is not None
                        or r.get("failure_reason") is not None
                        for r in results
                    )
                    if (
                        "coverage_complete" in report
                        and report["coverage_complete"] is not complete
                    ):
                        raise ValueError("Coverage flag contradicts logical results")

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
                            tuple(pillar_report["affected_services"]),
                        )
                    )
            if len(fingerprints) > 1:
                reasons.append(f"{sample}: pillars used different preparations")
        return GateDecision(not reasons, tuple(p for p in Pillar if p in coverage), tuple(reasons))
