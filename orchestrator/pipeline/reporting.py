"""One JSON, text and Markdown report; rendering never inspects target files."""

import json
import tempfile
from collections.abc import Mapping, Sequence
from io import StringIO
from pathlib import Path
from typing import TextIO

from orchestrator.pipeline.models import GateDecision, Pillar, PillarReport, PillarStatus
from orchestrator.reporting.explanations import report_summary
from orchestrator.reporting.grouping import ReportView
from orchestrator.reporting.markdown import MarkdownReporter, prose
from orchestrator.reporting.safety import redact
from orchestrator.reporting.terminal import TextReporter


def _analysis_complete(reports: Sequence[PillarReport], decision: GateDecision) -> bool:
    logical = next((r for r in reports if r.pillar is Pillar.LOGICAL), None)
    return bool(
        logical
        and logical.analysis_complete
        and not decision.operational_failure
        # Energy is report-only; a missing baseline leaves it incomplete, not the run.
        and not any(
            r.status is PillarStatus.INCOMPLETE for r in reports if r.pillar is not Pillar.ENERGY
        )
    )


def _energy_findings(reports: Sequence[PillarReport]) -> list[str]:
    energy = next((r for r in reports if r.pillar is Pillar.ENERGY), None)
    if energy is None or energy.analysis is None:
        return []
    return [f"{v.severity.value}: {v.issue}" for r in energy.analysis.results for v in r.violations]


def render_run(
    reports: Sequence[PillarReport],
    decision: GateDecision,
    *,
    reporter: TextReporter,
    stream: TextIO,
    policy_mode: str,
    output: Path,
    target_name: str,
) -> None:
    reporter._rule("MAZE · " + target_name, stream)
    logical = next((r for r in reports if r.pillar is Pillar.LOGICAL), None)
    reporter._line(
        "Run         " + ("Completed" if _analysis_complete(reports, decision) else "Incomplete"),
        stream,
        style="bold",
    )
    if logical and logical.analysis is not None and reporter.view is ReportView.OVERVIEW:
        reporter._attention(logical.analysis, stream)
    reporter._line("Basis       Captured source; runtime deployment unverified", stream)
    reporter._line(
        "Coverage    "
        + ("No recorded gaps" if all(r.coverage_complete for r in reports) else "Partial"),
        stream,
    )
    reporter._line(
        "Logical coverage    "
        + ("No recorded gaps" if logical and logical.coverage_complete else "Partial"),
        stream,
    )
    reporter._line(
        "Gate        " + ("Allowed" if decision.allowed else "Blocked"),
        stream,
        style="bold",
    )
    reporter._line(
        "Enforcement " + ("Off — report mode" if policy_mode == "report" else "On — enforce"),
        stream,
    )
    for reason in decision.reasons:
        reporter._line(reason, stream, indent="  ", style="yellow")
    reporter._line("Pillars", stream, style="bold")
    for report in reports:
        reporter._line(f"  {report.pillar.value:<10} {report.status.value}", stream)
        if report.reason:
            reporter._line(report.reason, stream, indent="    ", style="dim")
        if report.pillar is Pillar.ENERGY:
            for finding in _energy_findings(reports):
                reporter._line(finding, stream, indent="    ")
    if logical and logical.analysis is not None:
        from orchestrator.reporting.grouping import issue_groups

        reporter._line(
            "Findings    "
            + report_summary(
                logical.analysis,
                len(issue_groups(logical.analysis, overview=reporter.view is ReportView.OVERVIEW)),
            ).counts,
            stream,
        )
        reporter.render(
            logical.analysis,
            stream=stream,
            include_summary=False,
            include_footer=False,
            include_failures=False,
        )
    reporter._path_line("Reports", str(output), stream)


def require_fresh_output(directory: Path) -> None:
    if (directory / "summary.md").is_symlink() or any(
        (directory / name).exists() or (directory / name).is_symlink()
        for name in ("report.json", "report.txt")
    ):
        raise FileExistsError(
            "Report output exists or has a linked summary; use a fresh directory."
        )


def write_report(
    reports: Sequence[PillarReport],
    decision: GateDecision,
    directory: Path,
    *,
    target_name: str,
    tool_versions: Mapping[str, str] | None = None,
    view: ReportView = ReportView.OVERVIEW,
    policy_mode: str = "enforce",
) -> None:
    require_fresh_output(directory)
    directory.mkdir(parents=True, exist_ok=True)
    publishing = False
    try:
        with tempfile.TemporaryDirectory(
            prefix=f".{directory.name}-", dir=directory.parent
        ) as temporary:
            staging = Path(temporary)
            logical = next((r for r in reports if r.pillar is Pillar.LOGICAL), None)
            payload = {
                "schema_version": 1,
                "target": target_name,
                "analysis_complete": _analysis_complete(reports, decision),
                "coverage_complete": bool(logical and logical.coverage_complete),
                "policy_mode": policy_mode,
                "tool_versions": dict(tool_versions or {}),
                "decision": decision.to_dict(),
                "reports": [r.to_dict() for r in reports],
            }
            (staging / "report.json").write_text(redact(json.dumps(payload, indent=2)) + "\n")
            text = StringIO()
            render_run(
                reports,
                decision,
                reporter=TextReporter(view=view),
                stream=text,
                policy_mode=policy_mode,
                output=directory,
                target_name=target_name,
            )
            (staging / "report.txt").write_text(redact(text.getvalue()))
            summary = (
                "# MAZE · "
                + prose(target_name)
                + "\n\n"
                + f"Run: **{'Completed' if _analysis_complete(reports, decision) else 'Incomplete'}**.\n\n"
            )
            markdown = MarkdownReporter()
            if logical and logical.analysis is not None and view is ReportView.OVERVIEW:
                summary += markdown._render_failures(logical.analysis)
            summary += (
                f"Decision: **{'PASS' if decision.allowed else 'BLOCKED'}**. "
                + f"Enforcement: **{policy_mode}**.\n\n"
                + f"Coverage: **{'No recorded gaps' if all(r.coverage_complete for r in reports) else 'Partial'}**. "
                + f"Logical coverage: **{'No recorded gaps' if logical and logical.coverage_complete else 'Partial'}**.\n\n"
                + "Analysis uses captured source; runtime deployment is unverified.\n\n"
                + "| Pillar | Status |\n| --- | --- |\n"
                + "".join(f"| {r.pillar.value} | {r.status.value} |\n" for r in reports)
                + "\nSecurity is NOT_IMPLEMENTED. Energy reports static per-request work deltas "
                + "against a baseline, never blocks, and estimates no energy; metrics are null.\n\n"
            )
            for finding in _energy_findings(reports):
                summary += "- Energy " + prose(finding) + "\n"

            for reason in decision.reasons:
                summary += "- " + prose(reason) + "\n"
            if logical and logical.reason:
                summary += "\n" + prose(logical.reason) + "\n"
            if logical and logical.analysis is not None:
                summary += "\n" + markdown.render(
                    logical.analysis, view, include_outcome=False, include_failures=False
                )
            summary += "\nFull structured evidence: [report.json](report.json). Text: [report.txt](report.txt).\n"
            (staging / "summary.md").write_text(redact(summary))
            require_fresh_output(directory)
            publishing = True
            for name in ("report.txt", "summary.md", "report.json"):
                (staging / name).replace(directory / name)
    except BaseException:
        if publishing:
            (directory / "report.json").unlink(missing_ok=True)
        raise
