"""Portable staged CLI: prepare, analyze, gate, or run all stages locally."""

import argparse
import asyncio
import json
import sys
from dataclasses import replace
from pathlib import Path

from orchestrator.cli.arguments import DiagnosticArgumentParser
from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.analysis.settings import LogicalAnalysisSettings
from orchestrator.core.contracts.generation import ContractSource
from orchestrator.core.results import LogicalScope, Severity
from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.execution import timed, verify_timing_location
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.models import GateDecision, Pillar, PillarStatus
from orchestrator.pipeline.policy import DecisionPolicy
from orchestrator.pipeline.preparation.coordinator import prepare
from orchestrator.pipeline.preparation.models import PreparedAnalysis
from orchestrator.pipeline.reporting import render_pillar, write_decision, write_pillar
from orchestrator.reporting.grouping import ReportView
from orchestrator.reporting.terminal import TextReporter


def parser() -> argparse.ArgumentParser:
    cli = DiagnosticArgumentParser(description="MAZE zero-execution pipeline")
    stages = cli.add_subparsers(dest="stage", required=True)
    for stage in ("prepare", "analyze", "run"):
        command = stages.add_parser(stage)
        command.add_argument("--no-color", action="store_true", help="Disable colored output")
        command.add_argument("--target", required=True, type=Path)
        command.add_argument("--baseline", type=Path)
        command.add_argument("--output", required=True, type=Path)
        if stage == "run":
            command.add_argument("--require-complete-coverage", action="store_true")
        if stage in {"prepare", "run"}:
            command.add_argument(
                "--extraction-mode",
                type=ExtractionMode,
                choices=list(ExtractionMode),
                default=ExtractionMode.RESEARCH,
            )
            command.add_argument(
                "--deployment-context",
                type=Path,
                help="Source-local reviewed profile, environment and routing manifest",
            )
            command.add_argument(
                "--code2dfd",
                action="store_true",
                help="Compatibility alias for research topology (already the default)",
            )
            command.add_argument(
                "--java-dependencies",
                type=Path,
                help="Source-local per-service dependency JAR/provenance manifest",
            )
            command.add_argument(
                "--generate-openapi",
                type=Path,
                help="Source-local SmallRye compiled-input or AutoOAS source generation manifest",
            )
            command.add_argument(
                "--baseline-generate-openapi",
                type=Path,
                help="Generation manifest relative to baseline sources",
            )
            command.add_argument(
                "--contract-source",
                type=ContractSource,
                choices=list(ContractSource),
                default=ContractSource.AUTO,
                help="Prefer AutoOAS when available (auto), declared contracts or selected generated schemas",
            )
            command.add_argument(
                "--changed-files",
                type=Path,
                help="Newline-delimited paths relative to target; omitted means full scan",
            )
            command.add_argument("--sample", default="local")
            command.add_argument("--revision", default="local")
        if stage == "analyze":
            command.add_argument("--prepared", required=True, type=Path)
            command.add_argument("--pillar", required=True, type=Pillar, choices=list(Pillar))
        if stage in {"analyze", "run"}:
            command.add_argument(
                "--view", type=ReportView, choices=list(ReportView), default=ReportView.OVERVIEW
            )
            command.add_argument("--chain-length", type=int, default=4)
            command.add_argument("--hub-degree", type=int, default=5)
            command.add_argument(
                "--include-supporting-checks",
                action="store_true",
                help="Also run schema tooling and local controller declaration checks",
            )
    gate = stages.add_parser("gate")
    gate.add_argument("--no-color", action="store_true", help="Disable colored output")
    gate.add_argument("--require-complete-coverage", action="store_true")
    gate.add_argument("--chain-length", type=int, default=4, help="Expected chain threshold")
    gate.add_argument("--hub-degree", type=int, default=5, help="Expected hub threshold")
    gate.add_argument(
        "--include-supporting-checks", action="store_true", help="Expect supporting checks"
    )
    gate.add_argument("--input", required=True, type=Path)
    gate.add_argument("--output", required=True, type=Path)
    gate.add_argument(
        "--expected",
        required=True,
        type=Path,
        help="JSON mapping sample name to immutable source revision",
    )
    gate.add_argument("--jobs", type=Path, help="Optional JSON mapping job names to CI statuses")
    gate.add_argument(
        "--require",
        action="append",
        type=Pillar,
        choices=list(Pillar),
        help="Required implemented pillars; defaults to logical",
    )
    pilot = stages.add_parser(
        "pilot-microfreshener", help="Selected upstream research detectors; separate from CI gates"
    )
    pilot.add_argument("--no-color", action="store_true", help="Disable colored output")
    pilot.add_argument("--target", required=True, type=Path)
    pilot.add_argument("--prepared", required=True, type=Path)
    pilot.add_argument("--baseline", type=Path)
    pilot.add_argument("--output", required=True, type=Path)
    pilot.add_argument(
        "--detector",
        action="append",
        choices=("shared-persistency", "wobbly"),
        help="Repeat to select detectors; defaults to both",
    )
    return cli


async def execute(args: argparse.Namespace) -> int:
    if args.stage == "pilot-microfreshener":
        from orchestrator.pipeline.microfreshener import run_pilot

        prepared = PreparedAnalysis.load(args.prepared, args.target, args.baseline)
        result = await run_pilot(
            prepared,
            args.output,
            tuple(args.detector) if args.detector else ("shared-persistency", "wobbly"),
        )
        print((args.output / "summary.md").read_text())
        return result
    settings = (
        LogicalAnalysisSettings(
            args.chain_length,
            args.hub_degree,
            LogicalScope.CORE_AND_SUPPORTING_CHECKS
            if args.include_supporting_checks
            else LogicalScope.MICROSERVICE_CORE,
        )
        if args.stage != "prepare"
        else None
    )
    if args.stage == "gate":
        reports = []
        errors = []
        for path in args.input.rglob("report.json"):
            try:
                value = json.loads(path.read_text())
                if not isinstance(value, dict):
                    raise ValueError("Report must be an object")
                reports.append(value)
            except (ValueError, OSError) as exc:
                errors.append(f"Cannot read {path.name}: {type(exc).__name__}")
        expected = json.loads(args.expected.read_text())
        jobs = json.loads(args.jobs.read_text()) if args.jobs else {}
        if not isinstance(expected, dict) or not isinstance(jobs, dict):
            raise ValueError("Expected samples and job statuses must be JSON objects")
        decision = DecisionPolicy(
            frozenset(args.require or [Pillar.LOGICAL]),
            require_complete_coverage=args.require_complete_coverage,
            expected_settings=settings or LogicalAnalysisSettings(),
        ).evaluate(reports, expected, jobs)
        if errors:
            decision = GateDecision(False, decision.coverage, (*decision.reasons, *errors))
        write_decision(decision, args.output, reports)
        print((args.output / "summary.md").read_text())
        return int(not decision.allowed)
    output = args.output.resolve()
    if output.is_relative_to(args.target.resolve()) or (
        args.baseline is not None and output.is_relative_to(args.baseline.resolve())
    ):
        raise ValueError("Report output must be outside candidate and baseline source trees")
    if args.stage == "analyze":
        prepared = PreparedAnalysis.load(args.prepared, args.target, args.baseline)
        report = await analyze(
            prepared,
            args.pillar,
            args.chain_length,
            args.hub_degree,
            include_supporting_checks=args.include_supporting_checks,
        )
        write_pillar(
            report,
            args.output,
            source_root=prepared.cache.target,
            view=args.view,
        )
        render_pillar(
            report,
            source_root=prepared.cache.target,
            view=args.view,
            use_color=sys.stdout.isatty() and not args.no_color,
        )
        return int(report.status in {PillarStatus.FAILED, PillarStatus.INCOMPLETE})
    changes = None
    if args.changed_files:
        changes = tuple(line for line in args.changed_files.read_text().splitlines() if line)
        if any(Path(path).is_absolute() or ".." in Path(path).parts for path in changes):
            raise ValueError("Changed paths must be relative to target without traversal")
    prepared = await prepare(
        args.target,
        args.baseline,
        changes,
        generation_manifest=args.generate_openapi,
        baseline_generation_manifest=args.baseline_generate_openapi,
        contract_source=args.contract_source,
        java_dependency_manifest=args.java_dependencies,
        use_code2dfd=True if args.code2dfd else None,
        extraction_mode=args.extraction_mode,
        deployment_manifest=args.deployment_context,
    )
    prepared = replace(prepared, sample=args.sample, source_revision=args.revision)
    if args.stage == "prepare":
        prepared.save(args.output)
        print(
            f"Prepared {len(prepared.services)} service candidates; affected: {prepared.affected}"
        )
        return 0
    args.output.mkdir(parents=True, exist_ok=True)
    prepared.save(args.output / "prepared")
    pillar_reports = await asyncio.gather(
        *(
            analyze(
                prepared,
                pillar,
                args.chain_length,
                args.hub_degree,
                include_supporting_checks=args.include_supporting_checks,
            )
            for pillar in Pillar
        )
    )
    for pillar_report in pillar_reports:
        write_pillar(
            pillar_report,
            args.output / pillar_report.pillar.value,
            source_root=prepared.cache.target,
            view=args.view,
        )
    for pillar_report in pillar_reports:
        render_pillar(
            pillar_report,
            source_root=prepared.cache.target,
            view=args.view,
            use_color=sys.stdout.isatty() and not args.no_color,
        )
    serialized = [pillar_report.to_dict() for pillar_report in pillar_reports]
    decision = DecisionPolicy(
        require_complete_coverage=args.require_complete_coverage,
        expected_settings=settings or LogicalAnalysisSettings(),
    ).evaluate(serialized, {args.sample: args.revision})
    write_decision(decision, args.output / "decision", serialized)
    print((args.output / "decision/summary.md").read_text())
    return int(not decision.allowed)


def main() -> int:
    args = parser().parse_args()
    try:
        for root in (getattr(args, "target", None), getattr(args, "baseline", None)):
            if root is not None:
                verify_timing_location(root)
        with timed(f"pipeline.{args.stage}"):
            return asyncio.run(execute(args))
    except (ValueError, OSError, KeyError, TypeError, ScanError) as exc:
        TextReporter(use_color=sys.stderr.isatty() and not args.no_color).diagnostic(
            Severity.ERROR,
            "pipeline.incomplete",
            f"Pipeline incomplete: {exc}",
            sys.stderr,
            details=(f"Stage: {args.stage}",),
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
