"""Command-line entry point; orchestration and presentation live in packages."""

import asyncio
import sys
from collections.abc import Sequence
from dataclasses import replace

from orchestrator.cli.arguments import parse_options
from orchestrator.cli.registry import build_validators
from orchestrator.cli.reporting import TextReporter
from orchestrator.core.cache import ExtractionCache, extraction_scope
from orchestrator.core.models import LogicalScope
from orchestrator.core.runner import run_validators


async def main(argv: Sequence[str] | None = None) -> int:
    options = parse_options(argv)
    print(f"Analyzing {options.target}")
    with extraction_scope(ExtractionCache(options.target)):
        report = await run_validators(build_validators(options), options.target)
    report = replace(
        report,
        scope=LogicalScope.CORE_AND_SUPPORTING_CHECKS
        if options.include_supporting_checks
        else LogicalScope.MICROSERVICE_CORE,
    )
    TextReporter(
        use_color=not options.no_color and sys.stdout.isatty(),
        debug=options.debug,
        source_root=options.target,
    ).render(report)
    return report.exit_code


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
