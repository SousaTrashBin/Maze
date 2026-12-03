"""One JSON, text and Markdown report; rendering never inspects target files."""

import html
import json
import re
import tempfile
from collections.abc import Mapping, Sequence
from io import StringIO
from pathlib import Path
from typing import Any, TextIO

from orchestrator.pipeline.models import GateDecision, Pillar, PillarReport, PillarStatus
from orchestrator.reporting.explanations import report_summary
from orchestrator.reporting.grouping import ReportView
from orchestrator.reporting.markdown import MarkdownReporter, code, prose
from orchestrator.reporting.safety import redact, redact_json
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


_PILLAR_STATUS_LABELS = {
    PillarStatus.PASSED: "Passed",
    PillarStatus.FAILED: "Failed",
    PillarStatus.INCOMPLETE: "Incomplete",
    PillarStatus.NOT_IMPLEMENTED: "Unavailable",
}


def _pillar_status(report: PillarReport) -> str:
    if report.pillar is Pillar.ENERGY and report.status is PillarStatus.PASSED:
        return "Comparison complete"
    return _PILLAR_STATUS_LABELS[report.status]


_METRIC_BASIS_LABELS = {
    "cpu_seconds": "CPU seconds only (no power meter)",
    "cpu_seconds+dynamic_joules": "CPU seconds + hardware power attribution",
    "cpu_seconds+rapl_joules": "CPU seconds + hardware power attribution",
}

_ROLE_LABELS = {
    "application": "App service",
    "database": "Database",
}

_SEVERITY_LABELS = {
    "high": "High",
    "medium": "Medium",
    "low": "Low",
    "info": "Info",
}

_DRIFT_STATUS_LABELS = {
    "ok": "Passed",
    "drift_detected": "Drift detected",
    "incompatible": "Baseline mismatch",
    "unchecked": "Not checked",
}

_POLY_TERM_RE = re.compile(r"^([+-])(?:(\d+))?(?:n(?:\^(\d+))?)?$")


def _inline_code(text: str) -> str:
    return code(text.replace("\r", " "))


def _humanize_basis(basis: str, *, markdown: bool = False) -> str:
    label = _METRIC_BASIS_LABELS.get(basis)
    if label is not None:
        return label
    fallback = basis.replace("_", " ")
    return prose(fallback) if markdown else fallback


def _humanize_poly(expr: str) -> str:
    """Show how fixed and loop-dependent work contribute to the change."""
    tokens = expr.split()
    if not tokens:
        return expr
    parsed: list[tuple[str, int, int]] = []
    for tok in tokens:
        match = _POLY_TERM_RE.match(tok)
        if not match:
            return expr
        sign, raw_coeff, raw_deg = match.groups()
        has_n = "n" in tok
        if raw_coeff is None and not has_n:
            return expr
        coeff = int(raw_coeff) if raw_coeff is not None else 1
        degree = (int(raw_deg) if raw_deg is not None else 1) if has_n else 0
        parsed.append((sign, coeff, degree))

    parts: list[str] = []
    for sign, coeff, degree in parsed:
        if degree == 0:
            parts.append(f"{sign}{coeff}")
        elif degree == 1:
            parts.append(f"{sign}{coeff} × loop size")
        else:
            parts.append(f"{sign}{coeff} × loop size^{degree}")
    return " ".join(parts)


def _humanize_delta_item(name: str, expr: str, *, markdown: bool = False) -> str:
    if name == "data accesses":
        name = "data operations"
    elif name == "statements":
        name = "code statements"
    elif name.startswith("requests "):
        target = name.removeprefix("requests ")
        name = f"calls to {_inline_code(target) if markdown else target}"
    return f"{name} ({_humanize_poly(expr)})"


def _energy_violations(reports: Sequence[PillarReport]) -> list[Any]:
    energy = next((r for r in reports if r.pillar is Pillar.ENERGY), None)
    if energy is None or energy.analysis is None:
        return []
    violations = [v for r in energy.analysis.results for v in r.violations]
    return sorted(violations, key=lambda v: 0 if "[loop-amplified]" in v.issue else 1)


def _format_energy_finding(violation: Any, *, markdown: bool = False) -> str:
    sev = violation.severity.value
    loop_amplified = "[loop-amplified]" in violation.issue
    presentation = getattr(violation, "presentation", None)
    entities = getattr(presentation, "entities", ()) if presentation is not None else ()
    if entities:
        entry_val = next((e.value for e in entities if e.label == "Entry endpoint"), None)
        service_val = next((e.value for e in entities if e.label == "Service"), None)
        delta_items = [
            _humanize_delta_item(e.label, e.value, markdown=markdown)
            for e in entities
            if e.label not in ("Entry endpoint", "Service")
        ]
        if entry_val and service_val and delta_items:
            if " " in entry_val:
                entry_svc, operation = entry_val.split(" ", 1)
            else:
                entry_svc, operation = "", entry_val
            changes = "; ".join(delta_items)
            if markdown:
                loop_note = " *(grows inside a loop)*" if loop_amplified else ""
                via = f" (entry: {_inline_code(entry_svc)})" if entry_svc else ""
                return (
                    f"**{sev}:** {_inline_code(operation)}{via} changes "
                    f"{_inline_code(service_val)}{loop_note}: {changes}."
                )
            loop_note = " [grows in a loop]" if loop_amplified else ""
            via = f" (entry: {entry_svc})" if entry_svc else ""
            return f"{sev}: {operation}{via} changes {service_val}{loop_note}: {changes}."

    cleaned = violation.issue.replace("[loop-amplified]", "[grows in a loop]")
    return f"**{sev}:** {prose(cleaned)}" if markdown else f"{sev}: {cleaned}"


def _energy_findings(reports: Sequence[PillarReport], *, markdown: bool = False) -> list[str]:
    return [_format_energy_finding(v, markdown=markdown) for v in _energy_violations(reports)]


def _format_pct_range(rng: Mapping[str, Any] | None) -> str:
    if rng is None:
        return "n/a"
    lo, hi = float(rng["min"]), float(rng["max"])
    if abs(lo - hi) < 0.05:
        return f"{lo:+.1f}%"
    return f"{lo:+.1f}% to {hi:+.1f}%"


def _uncalibrated_hint(service: str, endpoints: Sequence[Mapping[str, Any]]) -> str | None:
    matched = [
        ep
        for ep in endpoints
        if ep.get("status") == "uncalibrated"
        and (ep.get("entry_service") == service or service in (ep.get("affected_services") or ()))
    ]
    if not matched:
        return None
    if all(ep.get("mix_requests", 0) == 0 for ep in matched):
        return "no_mix"
    if any("zero fitted" in ep.get("reason", "") for ep in matched):
        return "zero_cost"
    if any("baseline" in ep.get("reason", "").lower() for ep in matched):
        return "missing_baseline"
    return None


def _status_label(
    status: str,
    coverage_gaps: int,
    *,
    uncalibrated_hint: str | None = None,
) -> str:
    if status == "calibrated":
        return "Estimated"
    if status == "within_noise":
        return "Within noise"
    if status == "uncalibrated":
        if uncalibrated_hint == "no_mix":
            return "Uncalibrated (no traffic data)"
        if uncalibrated_hint == "zero_cost":
            return "Uncalibrated (zero fitted weight)"
        if uncalibrated_hint == "missing_baseline":
            return "Uncalibrated (no CPU baseline)"
        return "Uncalibrated"
    if status == "incomplete":
        return f"Missing call traces ({coverage_gaps})"
    if status == "unassessed":
        return "Added/removed (not compared)"
    return status


def _energy_verdict(
    metrics: Mapping[str, Any],
    findings: Sequence[str],
    cpu_pct: str,
) -> str:
    overall = metrics["overall"]
    if cpu_pct != "n/a":
        verdict = f"Estimated CPU change for the benchmark traffic mix: {cpu_pct}."
        if overall.get("partial_assessment"):
            verdict += " This estimate covers only the routes MAZE could assess."
        return verdict
    if findings or overall.get("partial_assessment"):
        return "MAZE could not estimate the overall CPU change. See coverage below."
    return "MAZE found no change in work per request on the routes it compared."


def _group_endpoint_reasons(
    endpoints: Sequence[Mapping[str, Any]],
) -> list[tuple[str, str, list[str]]]:
    grouped: dict[tuple[str, str], list[str]] = {}
    for ep in endpoints:
        status = ep["status"]
        if status not in ("uncalibrated", "incomplete", "unassessed"):
            continue
        key = (status, ep["reason"])
        label = f"{ep['entry_service']} {ep['method']} {ep['path']}"
        grouped.setdefault(key, []).append(label)
    return [(status, reason, labels) for (status, reason), labels in grouped.items()]


def _unmatched_mix_label(overall: Mapping[str, Any]) -> str | None:
    count = overall.get("unmatched_mix_requests", 0)
    return f"Unmatched workload mix: {count} request{'s' if count != 1 else ''}" if count else None


def _has_energy_attr(metrics: Mapping[str, Any]) -> bool:
    profile = metrics["profile"]
    overall = metrics["overall"]
    return (
        profile.get("energy_attribution_basis") is not None
        or overall.get("estimated_energy_change_percent_range") is not None
    )


def _confidence_warnings(profile: Mapping[str, Any]) -> list[str]:
    warnings: list[str] = []
    if profile["stale"]:
        warnings.append(
            f"Calibration profile is {profile['age_days']:.1f} days old "
            f"(limit: {profile['max_age_days']} days). Rerun calibration."
        )
    if profile["recalibration_needed"]:
        warnings.append("The drift check found that the profile needs recalibration.")
    if not profile.get("suppression_allowed", True):
        if not profile.get("held_out_validated", True):
            warnings.append(
                "MAZE keeps warnings for small changes until the profile passes held-out validation."
            )
        else:
            warnings.append(
                "MAZE keeps warnings for small changes when the profile expires or needs recalibration."
            )
    return warnings


def _render_energy_text(
    reports: Sequence[PillarReport],
    energy: PillarReport,
    reporter: TextReporter,
    stream: TextIO,
) -> None:
    metrics = energy.metrics
    if metrics is None:
        for finding in _energy_findings(reports, markdown=False):
            reporter._line(finding, stream, indent="    ")
        return
    profile = metrics["profile"]
    overall = metrics["overall"]
    endpoints = metrics["endpoints"]
    has_attr = _has_energy_attr(metrics)

    findings = _energy_findings(reports, markdown=False)
    cpu_pct = _format_pct_range(overall.get("estimated_cpu_change_percent_range"))
    energy_pct = _format_pct_range(overall.get("estimated_energy_change_percent_range"))
    reporter._line(_energy_verdict(metrics, findings, cpu_pct), stream, indent="    ")
    impact_title = "Estimated CPU and energy impact" if has_attr else "Estimated CPU impact"
    reporter._line(impact_title, stream, indent="    ")
    summary_parts = [
        f"Basis: {_humanize_basis(profile['metric_basis'])}",
        f"revision {profile['calibration_revision']}",
        f"loop range n={profile['n_range'][0]:g}..{profile['n_range'][1]:g}",
    ]
    if has_attr:
        summary_parts.append(f"Estimated energy change for the benchmark traffic mix: {energy_pct}")
    reporter._line(" | ".join(summary_parts), stream, indent="      ")

    for row in metrics["services"]:
        noise = (
            f"±{row['noise_band_percent']:.1f}%" if row["noise_band_percent"] is not None else "n/a"
        )
        hint = (
            _uncalibrated_hint(row["service"], endpoints)
            if row["status"] == "uncalibrated"
            else None
        )
        role_label = _ROLE_LABELS.get(row["role"], row["role"])
        sev_label = _SEVERITY_LABELS.get(row["severity"], row["severity"])
        parts = [
            f"CPU {_format_pct_range(row['estimated_cpu_change_percent_range'])}",
        ]
        if has_attr:
            parts.append(
                f"Energy attribution {_format_pct_range(row['estimated_energy_change_percent_range'])}"
            )
        parts.append(f"normal noise {noise}")
        reporter._line(
            f"{row['service']} [{role_label}] ({sev_label}): "
            + ", ".join(parts)
            + f" -> {_status_label(row['status'], row['coverage_gaps'], uncalibrated_hint=hint)}",
            stream,
            indent="      ",
        )
    if has_attr:
        reporter._line(
            "MAZE estimates each service and database’s share from hardware-domain RAPL readings.",
            stream,
            indent="      ",
        )

    if findings:
        reporter._line("Changes in work per request", stream, indent="    ")
        for finding in findings:
            reporter._line(finding, stream, indent="      ")

    reporter._line("Calibration and route coverage", stream, indent="    ")
    counts = overall["status_counts"]
    reporter._line(
        f"Changed routes: {counts['calibrated']} estimated, "
        f"{counts['within_noise']} within noise, "
        f"{counts['uncalibrated']} uncalibrated, "
        f"{counts['incomplete']} missing traces, "
        f"{counts.get('unassessed', 0)} added/removed (not compared)",
        stream,
        indent="      ",
    )
    if unmatched := _unmatched_mix_label(overall):
        reporter._line(unmatched, stream, indent="      ")
    for warning in _confidence_warnings(profile):
        reporter._line(f"WARNING: {warning}", stream, indent="      ")
    if profile.get("drift_reason"):
        drift_label = _DRIFT_STATUS_LABELS.get(
            profile.get("drift_status", "unknown"), profile.get("drift_status", "unknown")
        )
        reporter._line(
            f"Drift check ({drift_label}): {profile['drift_reason']}",
            stream,
            indent="      ",
        )
    for _status, reason, labels in _group_endpoint_reasons(endpoints):
        reporter._line(f"{reason} ({len(labels)} affected)", stream, indent="      ")
        for label in labels:
            reporter._line(f"- {label}", stream, indent="        ")


def _render_energy_markdown(reports: Sequence[PillarReport], energy: PillarReport) -> str:
    metrics = energy.metrics
    assert metrics is not None
    profile = metrics["profile"]
    overall = metrics["overall"]
    endpoints = metrics["endpoints"]
    has_attr = _has_energy_attr(metrics)

    findings = _energy_findings(reports, markdown=True)
    cpu_pct = _format_pct_range(overall.get("estimated_cpu_change_percent_range"))
    energy_pct = _format_pct_range(overall.get("estimated_energy_change_percent_range"))
    impact_title = "Estimated CPU and energy impact" if has_attr else "Estimated CPU impact"
    lines = [
        f"### {impact_title}\n\n",
        _energy_verdict(metrics, findings, cpu_pct) + "\n\n",
    ]
    meta_parts = [
        f"Basis: **{_humanize_basis(profile['metric_basis'], markdown=True)}**",
        f"Revision: {_inline_code(profile['calibration_revision'])}",
        f"Loop size tested: `n={profile['n_range'][0]:g}..{profile['n_range'][1]:g}`",
    ]
    if has_attr:
        meta_parts.append(
            f"Estimated energy change for the benchmark traffic mix: **{energy_pct}**"
        )
    lines.append(" · ".join(meta_parts) + "\n\n")

    if metrics["services"]:
        headers = ["Service", "Role", "Severity", "Estimated CPU change"]
        if has_attr:
            headers.append("Estimated energy change")
        headers.extend(["Typical CPU variation", "Status"])
        lines.append("| " + " | ".join(headers) + " |\n")
        lines.append("| " + " | ".join("---" for _ in headers) + " |\n")
        for row in metrics["services"]:
            noise = (
                f"±{row['noise_band_percent']:.1f}%"
                if row["noise_band_percent"] is not None
                else "n/a"
            )
            hint = (
                _uncalibrated_hint(row["service"], endpoints)
                if row["status"] == "uncalibrated"
                else None
            )
            status_raw = row["status"]
            status = _status_label(status_raw, row["coverage_gaps"], uncalibrated_hint=hint)
            if status_raw == status:
                status = prose(status)
            role = _ROLE_LABELS.get(row["role"]) or prose(row["role"])
            sev = _SEVERITY_LABELS.get(row["severity"]) or prose(row["severity"])
            cells = [
                prose(row["service"]),
                role,
                sev,
                _format_pct_range(row["estimated_cpu_change_percent_range"]),
            ]
            if has_attr:
                cells.append(_format_pct_range(row["estimated_energy_change_percent_range"]))
            cells.extend([noise, status])
            lines.append("| " + " | ".join(cells) + " |\n")
        if has_attr:
            lines.append(
                "\n_MAZE estimates each service and database’s energy change from hardware-domain RAPL "
                "readings. Only CPU variation is used to decide whether to suppress a warning._\n"
            )

    if findings:
        lines.append("\n### Changes in work per request\n\n")
        lines.extend(f"- {finding}\n" for finding in findings)

    lines.append("\n### Calibration and route coverage\n\n")
    counts = overall["status_counts"]
    lines.append(
        f"Changed routes: **{counts['calibrated']}** estimated · "
        f"**{counts['within_noise']}** within noise · "
        f"**{counts['uncalibrated']}** uncalibrated · "
        f"**{counts['incomplete']}** missing traces · "
        f"**{counts.get('unassessed', 0)}** added/removed (not compared)\n\n"
    )
    if unmatched := _unmatched_mix_label(overall):
        lines.append(f"- {unmatched}\n")
    for warning in _confidence_warnings(profile):
        lines.append(f"- **WARNING:** {warning}\n")
    if profile.get("drift_reason"):
        raw_status = profile.get("drift_status", "unknown")
        drift_label = _DRIFT_STATUS_LABELS.get(raw_status) or prose(raw_status)
        lines.append(f"- **Drift check ({drift_label}):** {prose(profile['drift_reason'])}\n")
    if (
        not profile["energy_qualified"]
        and overall.get("estimated_energy_change_percent_range") is not None
    ):
        lines.append(
            "- **Note:** Metered dynamic energy has not passed 10-pair campaign qualification; "
            "treat energy percentages as directional alongside CPU percentages.\n"
        )
    for _status, reason, labels in _group_endpoint_reasons(endpoints):
        if len(labels) <= 3:
            safe_reason = prose(reason)
            joined = ", ".join(_inline_code(lbl) for lbl in labels)
            lines.append(f"- **{safe_reason}:** {joined}\n")
        else:
            safe_reason = html.escape(reason, quote=False).replace("\n", " ")
            lines.append(
                f"\n<details>\n<summary>{len(labels)} endpoints: {safe_reason}</summary>\n\n"
            )
            for label in labels:
                lines.append(f"- {_inline_code(label)}\n")
            lines.append("\n</details>\n")
    lines.append("\n")
    return "".join(lines)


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
        "Findings enforcement "
        + ("Off — report mode" if policy_mode == "report" else "On — enforce"),
        stream,
    )
    for reason in decision.reasons:
        reporter._line(reason, stream, indent="  ", style="yellow")
    reporter._line("Pillars", stream, style="bold")
    for report in reports:
        reporter._line(f"  {report.pillar.value.title():<10} {_pillar_status(report)}", stream)
        if report.reason:
            reporter._line(report.reason, stream, indent="    ", style="dim")
        if report.pillar is Pillar.ENERGY:
            _render_energy_text(reports, report, reporter, stream)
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
            (staging / "report.json").write_text(json.dumps(redact_json(payload), indent=2) + "\n")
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
            energy = next((r for r in reports if r.pillar is Pillar.ENERGY), None)
            summary += (
                f"Gate: **{'Allowed' if decision.allowed else 'Blocked'}**. "
                + f"Findings enforcement: **{'Off (report mode)' if policy_mode == 'report' else 'On'}**.\n\n"
                + f"Coverage: **{'No recorded gaps' if all(r.coverage_complete for r in reports) else 'Partial'}**. "
                + f"Logical coverage: **{'No recorded gaps' if logical and logical.coverage_complete else 'Partial'}**.\n\n"
                + "Analysis input: captured source. Runtime deployment is unverified.\n\n"
                + "| Pillar | Status |\n| --- | --- |\n"
                + "".join(f"| {r.pillar.value.title()} | {_pillar_status(r)} |\n" for r in reports)
                + "\n"
                + "Energy findings are advisory.\n\n"
            )
            if energy is not None and energy.metrics is not None:
                summary += _render_energy_markdown(reports, energy)
            else:
                if energy is not None and energy.reason:
                    summary += "- Energy note: " + prose(energy.reason) + "\n"
                for finding in _energy_findings(reports, markdown=True):
                    summary += "- " + finding + "\n"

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
