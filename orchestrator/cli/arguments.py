import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

from orchestrator.cli.options import AnalysisOptions
from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.contracts.generation import ContractSource
from orchestrator.core.results import Severity
from orchestrator.logical_analysis.registry import AnalysisGroup
from orchestrator.reporting.grouping import ReportView
from orchestrator.reporting.terminal import TextReporter


class DiagnosticArgumentParser(argparse.ArgumentParser):
    """Keep usage errors consistent with analyzer diagnostics and exit with status 2."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        TextReporter(use_color="--no-color" not in sys.argv and sys.stderr.isatty()).diagnostic(
            Severity.ERROR,
            "cli.arguments",
            message,
            sys.stderr,
            details=("Help: Run with --help for usage.",),
        )
        self.exit(2)


def parse_options(argv: Sequence[str] | None = None) -> AnalysisOptions:
    parser = DiagnosticArgumentParser(description="MAZE static microservice validation")
    parser.add_argument("--target", "-t", required=True, type=Path, help="Target directory to scan")
    parser.add_argument("--infra", "-i", action="store_true", help="Run infrastructure validators")
    parser.add_argument("--contract", "-c", action="store_true", help="Run contract validators")
    parser.add_argument("--graph", "-g", action="store_true", help="Run topology validators")
    parser.add_argument(
        "--all", "-a", action="store_true", help="Run core logical checks in all groups"
    )
    parser.add_argument("--no-color", action="store_true", help="Disable colored output")
    parser.add_argument(
        "--code2dfd",
        action="store_true",
        help="Compatibility alias for research topology (already the default)",
    )
    parser.add_argument(
        "--extraction-mode",
        type=ExtractionMode,
        choices=list(ExtractionMode),
        default=ExtractionMode.RESEARCH,
    )
    parser.add_argument(
        "--contract-source",
        type=ContractSource,
        choices=list(ContractSource),
        default=ContractSource.AUTO,
    )
    parser.add_argument("--generate-openapi", type=Path)
    parser.add_argument("--deployment-context", type=Path)
    parser.add_argument(
        "--view",
        type=ReportView,
        choices=list(ReportView),
        default=ReportView.OVERVIEW,
        help="Report presentation (default: overview); JSON and policy are unchanged",
    )
    parser.add_argument(
        "--baseline", "-b", type=Path, help="Baseline directory of existing OpenAPI specs"
    )
    parser.add_argument(
        "--chain-length",
        type=int,
        default=4,
        help="Minimum suspicious chain length in services (default: 4)",
    )
    parser.add_argument(
        "--hub-degree", type=int, default=5, help="Minimum suspicious in/out degree (default: 5)"
    )
    parser.add_argument(
        "--include-supporting-checks",
        action="store_true",
        help="Also run schema tooling and local controller declaration checks",
    )
    args = parser.parse_args(argv)
    target = args.target.resolve()
    if not target.is_dir():
        parser.error(f"Target directory not found: {target}")
    baseline = args.baseline.resolve() if args.baseline is not None else None
    if baseline is not None and not baseline.is_dir():
        parser.error("--baseline must be an existing directory")
    groups = frozenset(group for group in AnalysisGroup if args.all or getattr(args, group.value))
    if not groups:
        parser.error("No validators selected. Use --infra, --contract, --graph, or --all.")
    if args.code2dfd and AnalysisGroup.GRAPH not in groups:
        parser.error("--code2dfd requires --graph or --all.")
    if args.code2dfd and args.extraction_mode is ExtractionMode.NATIVE:
        parser.error("--code2dfd conflicts with --extraction-mode native.")
    try:
        return AnalysisOptions(
            target=target,
            groups=groups,
            baseline=baseline,
            chain_length=args.chain_length,
            hub_degree=args.hub_degree,
            no_color=args.no_color,
            view=args.view,
            include_supporting_checks=args.include_supporting_checks,
            use_code2dfd=True if args.code2dfd else None,
            extraction_mode=args.extraction_mode,
            contract_source=args.contract_source,
            generation_manifest=args.generate_openapi,
            deployment_manifest=args.deployment_context,
        )
    except ValueError as exc:
        parser.error(str(exc))
