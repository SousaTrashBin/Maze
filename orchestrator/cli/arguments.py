import argparse
from collections.abc import Sequence
from pathlib import Path

from orchestrator.cli.options import AnalysisGroup, AnalysisOptions


def parse_options(argv: Sequence[str] | None = None) -> AnalysisOptions:
    parser = argparse.ArgumentParser(description="MAZE static microservice validation")
    parser.add_argument("--target", "-t", required=True, type=Path, help="Target directory to scan")
    parser.add_argument("--infra", "-i", action="store_true", help="Run infrastructure validators")
    parser.add_argument("--contract", "-c", action="store_true", help="Run contract validators")
    parser.add_argument("--graph", "-g", action="store_true", help="Run topology validators")
    parser.add_argument(
        "--all", "-a", action="store_true", help="Run core logical checks in all groups"
    )
    parser.add_argument("--no-color", action="store_true", help="Disable colored output")
    parser.add_argument(
        "--debug", action="store_true", help="Show coverage details and all validator statuses"
    )
    parser.add_argument(
        "--baseline", "-b", type=Path, help="Baseline directory of existing OpenAPI specs"
    )
    parser.add_argument(
        "--generate-openapi", action="store_true", help="Deprecated: generation is rejected"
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
    if args.generate_openapi:
        parser.error(
            "--generate-openapi is disabled: Maven plugins may execute target code. Supply existing specs."
        )
    target = args.target.resolve()
    if not target.is_dir():
        parser.error(f"Target directory not found: {target}")
    baseline = args.baseline.resolve() if args.baseline is not None else None
    if baseline is not None and not baseline.is_dir():
        parser.error("--baseline must be an existing directory")
    groups = frozenset(group for group in AnalysisGroup if args.all or getattr(args, group.value))
    if not groups:
        parser.error("No validators selected. Use --infra, --contract, --graph, or --all.")
    try:
        return AnalysisOptions(
            target=target,
            groups=groups,
            baseline=baseline,
            chain_length=args.chain_length,
            hub_degree=args.hub_degree,
            no_color=args.no_color,
            debug=args.debug,
            include_supporting_checks=args.include_supporting_checks,
        )
    except ValueError as exc:
        parser.error(str(exc))
