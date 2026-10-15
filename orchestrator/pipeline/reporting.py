"""Reports are CLI artifacts, not GitHub-specific orchestration logic."""

import json
import sys
from io import StringIO
from pathlib import Path
from typing import TextIO

from orchestrator.pipeline.models import GateDecision, PillarReport
from orchestrator.reporting.grouping import ReportView
from orchestrator.reporting.markdown import MarkdownReporter, SourceLinks, code, prose
from orchestrator.reporting.terminal import TextReporter


def render_pillar(
    report: PillarReport,
    *,
    stream: TextIO | None = None,
    source_root: Path | None = None,
    view: ReportView = ReportView.OVERVIEW,
    use_color: bool = False,
) -> None:
    """Share the Rich layout between saved plain text and interactive pipeline output."""
    stream = sys.stdout if stream is None else stream
    reporter = TextReporter(
        source_root=source_root,
        view=view,
        use_color=use_color,
        heading=f"MAZE {report.pillar} analysis",
        outcome=f"Reported outcome: {report.status}",
    )
    if report.analysis:
        reporter.render(report.analysis, stream=stream)
    else:
        reporter.render_unimplemented(
            f"{report.pillar}: {report.status}",
            report.reason or "No analyzer is available.",
            stream=stream,
        )


def write_pillar(
    report: PillarReport,
    directory: Path,
    *,
    source_root: Path | None = None,
    view: ReportView = ReportView.OVERVIEW,
) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "report.json").write_text(json.dumps(report.to_dict(), indent=2) + "\n")
    summary = f"## {prose(report.sample)}: {report.pillar}\n\nStatus: **{report.status}**\n\n"
    context = (
        f"Source revision: {code(report.source_revision)}\n\n"
        f"Affected-service scope: {prose(', '.join(report.affected_services) or 'not supplied')}\n\n"
    )
    if report.deployment_context_name:
        context += (
            f"Selected deployment: {prose(report.deployment_context_name)}\n\n"
            f"Deployment fingerprint: {code(report.deployment_context_fingerprint or '')}\n\n"
        )
    if report.analysis_settings:
        context += (
            f"Chain length: {report.analysis_settings.chain_length}; "
            f"hub degree: {report.analysis_settings.hub_degree}.\n\n"
            f"Settings fingerprint: `{report.analysis_settings.fingerprint}`\n\n"
        )
    rendered: dict[ReportView, str] = {}
    for selected in ReportView:
        output = StringIO()
        render_pillar(report, source_root=source_root, view=selected, stream=output)
        rendered[selected] = output.getvalue()
    (directory / "report.txt").write_text(rendered[view])
    (directory / "detailed.txt").write_text(rendered[ReportView.DETAILED])
    (directory / "debug.txt").write_text(rendered[ReportView.DEBUG])
    markdown = MarkdownReporter(
        source_root, SourceLinks.discover(source_root, report.source_revision)
    )
    if report.analysis:
        summary += markdown.render(report.analysis, include_outcome=False)
    else:
        summary += f"{prose(report.reason or 'No analysis available.')}\n\nAnalysis completeness: unimplemented; metrics: null.\n"
    summary += "\n<details>\n<summary>Report context</summary>\n\n" + context + "\n</details>\n"
    if report.analysis:
        summary += "\n<details>\n<summary>All findings — detailed view</summary>\n\n"
        summary += markdown.render(report.analysis, ReportView.DETAILED) + "\n</details>\n"
        summary += (
            "\n<details>\n<summary>Debug — check statuses, coverage and tool messages</summary>\n\n"
        )
        summary += markdown.render(report.analysis, ReportView.DEBUG) + "\n</details>\n"
    summary += "\nFull evidence: [report.json](report.json). Saved views: [detailed.txt](detailed.txt), [debug.txt](debug.txt).\n"
    (directory / "summary.md").write_text(summary)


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
    # Link the shared pillar summaries rather than replacing issue groups with gate counts.
    for report in sorted(
        reports, key=lambda r: (str(r.get("sample", "")), str(r.get("pillar", "")))
    ):
        pillar = report.get("pillar")
        if pillar in {"logical", "security", "energy"}:
            summary += f"\n{report.get('sample')}: {pillar} **{report.get('status')}** — see the {pillar} `summary.md` for every issue group and expandable evidence.\n"
    (directory / "summary.md").write_text(summary)
