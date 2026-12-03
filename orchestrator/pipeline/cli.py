"""Run source ingestion, the three pillars and one unified CI report."""

import argparse
import asyncio
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import replace
from io import StringIO
from pathlib import Path
from stat import S_ISDIR

from orchestrator.core.analysis.checks import required_check_ids
from orchestrator.core.analysis.settings import LogicalAnalysisSettings
from orchestrator.core.application import ApplicationModel
from orchestrator.core.energy.calibration import CalibrationProfile, load_calibration_profile
from orchestrator.core.results import AnalysisReport, LogicalScope, ValidationResult
from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.execution import (
    Execution,
    execution_scope,
    timed,
    verify_timing_location,
)
from orchestrator.pipeline.analysis import UNAVAILABLE_REASON, analyze, report_identity
from orchestrator.pipeline.models import Pillar, PillarReport, PillarStatus
from orchestrator.pipeline.policy import DecisionPolicy
from orchestrator.pipeline.reporting import render_run, require_fresh_output, write_report
from orchestrator.reporting.grouping import ReportView
from orchestrator.reporting.safety import redact
from orchestrator.reporting.session import ConsoleSession
from orchestrator.reporting.terminal import TextReporter


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    run = result.add_subparsers(dest="stage", required=True).add_parser("run", allow_abbrev=False)
    run.add_argument("--target", required=True, type=Path)
    run.add_argument(
        "--output",
        type=Path,
        help="Report directory (default: a fresh maze-reports-* directory in system temporary storage)",
    )
    run.add_argument("--baseline", type=Path)
    run.add_argument("--energy-calibration", type=Path)
    run.add_argument("--deployment-context", type=Path)
    run.add_argument(
        "--view", type=ReportView, choices=list(ReportView), default=ReportView.OVERVIEW
    )
    run.add_argument("--no-color", action="store_true")
    run.add_argument("--chain-length", type=int, default=4)
    run.add_argument("--hub-degree", type=int, default=5)
    run.add_argument("--require-complete-coverage", action="store_true")
    run.add_argument("--policy-mode", choices=("enforce", "report"), default="enforce")
    return result


def folder_missing(path: Path) -> bool:
    # Path.is_dir() hides permission errors on Python 3.14.
    try:
        return not S_ISDIR(path.stat().st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False


def failed_reports(
    reason: str,
    settings: LogicalAnalysisSettings,
    model: ApplicationModel | None = None,
) -> tuple[PillarReport, ...]:
    reports = []
    for pillar in Pillar:
        identity = (
            report_identity(model, pillar)
            if model is not None
            else PillarReport(pillar, PillarStatus.NOT_IMPLEMENTED, "", "")
        )
        if pillar is Pillar.LOGICAL:
            identity = replace(
                identity,
                status=PillarStatus.INCOMPLETE,
                reason=reason,
                analysis_settings=settings,
                analysis=AnalysisReport(
                    tuple(
                        ValidationResult(
                            validator_name=check.value,
                            check_id=check,
                            failure_reason=reason,
                        )
                        for check in sorted(required_check_ids(settings.scope))
                    ),
                    settings.scope,
                ),
            )
        elif pillar is Pillar.ENERGY:
            identity = replace(identity, status=PillarStatus.INCOMPLETE, reason=reason)
        else:
            identity = replace(identity, reason=UNAVAILABLE_REASON)
        reports.append(identity)
    return tuple(reports)


async def execute(args: argparse.Namespace) -> int:
    from orchestrator.pipeline.ingestion import build_application_model

    target = args.target.resolve()
    output = (
        args.output.resolve() if args.output is not None else Path(tempfile.gettempdir()).resolve()
    )
    baseline = args.baseline.resolve() if args.baseline is not None else None
    if output.is_relative_to(target) or (baseline is not None and output.is_relative_to(baseline)):
        raise ValueError(
            "Reports must be outside candidate and baseline source trees; choose --output elsewhere"
        )
    if args.output is not None:
        require_fresh_output(output)
    energy_calibration: CalibrationProfile | None = None
    energy_calibration_error: str | None = None
    if args.energy_calibration is not None:
        try:
            energy_calibration = load_calibration_profile(args.energy_calibration.resolve())
        except (OSError, ValueError) as exc:
            energy_calibration_error = (
                f"Calibration profile ignored ({type(exc).__name__}): {exc}; "
                "falling back to structural diff."
            )
    settings = LogicalAnalysisSettings(
        args.chain_length,
        args.hub_degree,
        LogicalScope.CORE_AND_SUPPORTING_CHECKS,
    )
    if args.output is None:
        output = Path(tempfile.mkdtemp(prefix="maze-reports-", dir=output))
    reporter = TextReporter(view=args.view, use_color=not args.no_color and sys.stdout.isatty())
    session = ConsoleSession(reporter)
    policy = DecisionPolicy(
        require_complete_coverage=args.require_complete_coverage, expected_settings=settings
    )
    model = None
    cancellation: asyncio.CancelledError | None = None
    try:
        with execution_scope(
            Execution(
                timings_directory=output / "performance" if args.view is ReportView.DEBUG else None
            )
        ):
            verify_timing_location(target)
            if baseline is not None:
                verify_timing_location(baseline)
            with timed("pipeline.ingestion"), session.stage("Reading application sources"):
                model = await build_application_model(
                    target, baseline, deployment_context=args.deployment_context
                )
            with timed("pipeline.analysis"), session.stage("Checking captured sources"):
                reports = tuple(
                    [
                        await analyze(
                            model,
                            pillar,
                            settings.chain_length,
                            settings.hub_degree,
                            energy_calibration=energy_calibration,
                            energy_calibration_error=energy_calibration_error,
                        )
                        for pillar in Pillar
                    ]
                )
    except asyncio.CancelledError as exc:
        cancellation = exc
        reports = failed_reports("Analysis was cancelled.", settings, model)
    except Exception as exc:
        # Parser diagnostics can contain raw credentials from configuration files.
        # Folder names stay out of CI logs.
        if isinstance(exc, ScanError):
            reason = str(exc)
        elif folder_missing(target):
            reason = "Target folder not found."
        else:
            reason = f"Analysis failed ({type(exc).__name__})."
        reports = failed_reports(reason, settings, model)
    decision = policy.evaluate(reports)
    published = False
    try:
        write_report(
            reports,
            decision,
            output,
            target_name=model.target_name if model else target.name,
            tool_versions=model.tool_versions if model else None,
            view=args.view,
            policy_mode=args.policy_mode,
        )
        published = True
        terminal = StringIO()
        render_run(
            reports,
            decision,
            reporter=reporter,
            stream=terminal,
            policy_mode=args.policy_mode,
            output=output,
            target_name=model.target_name if model else target.name,
        )
        # CI logs are published too; mask credentials the same way as the report files.
        session.output.write(redact(terminal.getvalue()))
    except BaseException as exc:
        message = f"Report publication failed ({type(exc).__name__})."
        try:
            if published:
                (output / "report.json").unlink(missing_ok=True)
            output.mkdir(parents=True, exist_ok=True)
            (output / "summary.md").write_text("# MAZE analysis incomplete\n\n" + message + "\n")
        except OSError:
            pass
        print("MAZE: " + message, file=sys.stderr)
        if cancellation is not None:
            raise cancellation from None
        if isinstance(exc, Exception):
            return 1
        raise
    if cancellation is not None:
        raise cancellation
    return int(
        decision.operational_failure
        or (
            args.require_complete_coverage
            and any(
                report.pillar is Pillar.LOGICAL and not report.coverage_complete
                for report in reports
            )
        )
        or (args.policy_mode == "enforce" and not decision.allowed)
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return asyncio.run(execute(args))
    except (KeyboardInterrupt, asyncio.CancelledError):
        return 130
    except (OSError, ValueError) as exc:
        print(f"MAZE: {exc}", file=sys.stderr)
        return 1
