"""Reports are CLI artifacts, not GitHub-specific orchestration logic."""

import json
from pathlib import Path

from orchestrator.cli.reporting import TextReporter
from orchestrator.pipeline.models import GateDecision, PillarReport


def write_pillar(report: PillarReport, directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "report.json").write_text(json.dumps(report.to_dict(), indent=2) + "\n")
    with (directory / "report.txt").open("w") as stream:
        if report.analysis_settings:
            print(
                f"Analysis settings: scope={report.analysis_settings.scope.value}, "
                f"chain length={report.analysis_settings.chain_length}, "
                f"hub degree={report.analysis_settings.hub_degree}\n",
                file=stream,
            )
        if report.analysis:
            TextReporter().render(report.analysis, stream=stream)
        else:
            print(f"{report.pillar}: {report.status} — {report.reason}", file=stream)
    summary = (
        f"## {report.sample}: {report.pillar}\n\nStatus: **{report.status}**\n\n"
        f"Source revision: `{report.source_revision}`\n\n"
        f"Affected services: {', '.join(report.affected_services) or 'none'}\n\n"
    )
    if report.analysis_settings:
        summary += (
            f"Chain length: {report.analysis_settings.chain_length}; "
            f"hub degree: {report.analysis_settings.hub_degree}.\n\n"
            f"Settings fingerprint: `{report.analysis_settings.fingerprint}`\n\n"
        )
    if report.analysis:
        if report.analysis.scope is not None:
            summary += f"Logical scope: `{report.analysis.scope.value}`\n\n"
        summary += "| Validator | Status | Findings |\n| --- | --- | --- |\n"
        summary += (
            "\n".join(
                f"| {r.validator_name} | {r.status.value} | {r.violations_count} |"
                for r in report.analysis.results
            )
            + "\n"
        )
        summary += "\n" + "\n".join(report.analysis.notes) + "\n"
        summary += (
            "\nStatic coverage complete: **" + str(report.to_dict()["coverage_complete"]) + "**\n"
        )
        for result in report.analysis.results:
            for issue in result.coverage:
                summary += f"\n- {issue.reason.value}: {issue.file}:{issue.line} — {issue.detail}"

    else:
        summary += report.reason or ""
    (directory / "summary.md").write_text(summary + "\n")


def write_decision(decision: GateDecision, directory: Path, reports: list[dict]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "unified.json").write_text(
        json.dumps(
            {"schema_version": 1, "decision": decision.to_dict(), "reports": reports}, indent=2
        )
        + "\n"
    )
    summary = (
        "# Unified static gate\n\n"
        f"Decision: **{'PASS' if decision.allowed else 'BLOCKED'}**\n\n"
        f"Implemented coverage: {', '.join(decision.to_dict()['coverage']) or 'none'}.\n\n"
        "Security/energy NOT_IMPLEMENTED is partial coverage, not a passing analysis.\n\n"
        + "\n".join(f"- {reason}" for reason in decision.reasons)
        + "\n"
    )
    (directory / "summary.md").write_text(summary)
