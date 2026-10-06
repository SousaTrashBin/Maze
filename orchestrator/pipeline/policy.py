"""Decisions are independent of GitHub and reject missing or inconsistent reports."""

from collections.abc import Mapping, Sequence
from typing import Any

from orchestrator.pipeline.models import GateDecision, Pillar, PillarStatus


class DecisionPolicy:
    def __init__(
        self,
        required: frozenset[Pillar] = frozenset({Pillar.LOGICAL}),
        *,
        require_complete_coverage: bool = False,
    ) -> None:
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
            try:
                sample, pillar = report["sample"], Pillar(report["pillar"])
                status = PillarStatus(report["status"])
                if report.get("schema_version") != 1 or sample not in expected:
                    raise ValueError("Unknown schema or unexpected sample")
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
                            for r in results
                        )
                    ):
                        raise ValueError("Invalid or incomplete logical results")
                    complete = not any(
                        r.get("coverage") or r.get("skipped_reason") for r in results
                    )
                    if (
                        "coverage_complete" in report
                        and report["coverage_complete"] is not complete
                    ):
                        raise ValueError("Coverage flag contradicts logical results")

            except (KeyError, TypeError, ValueError, AttributeError) as exc:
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
