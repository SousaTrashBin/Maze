"""Command-line entry point; orchestration and presentation live in packages."""

import asyncio
import sys
from collections.abc import Sequence
from dataclasses import replace

from orchestrator.cli.arguments import parse_options
from orchestrator.cli.registry import build_validators
from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.analysis.runner import run_validators
from orchestrator.core.discovery.deployment import load_context
from orchestrator.core.results import LogicalScope, Severity
from orchestrator.core.tooling.errors import ScanError
from orchestrator.reporting.terminal import TextReporter


async def main(argv: Sequence[str] | None = None) -> int:
    options = parse_options(argv)
    print(f"Analyzing {options.target}")
    cache = ExtractionCache(
        options.target,
        use_code2dfd=options.use_code2dfd,
        extraction_mode=options.extraction_mode,
        generation_manifest=options.generation_manifest,
    )
    if options.deployment_manifest:
        cache.deployment_context = load_context(options.target, options.deployment_manifest)
    context = AnalysisContext(cache, contract_source=options.contract_source)
    report = await run_validators(build_validators(options), options.target, context=context)
    report = replace(
        report,
        scope=LogicalScope.CORE_AND_SUPPORTING_CHECKS
        if options.include_supporting_checks
        else LogicalScope.MICROSERVICE_CORE,
    )
    TextReporter(
        use_color=not options.no_color and sys.stdout.isatty(),
        view=options.view,
        source_root=options.target,
    ).render(report)
    return report.exit_code


def run() -> int:
    try:
        exit_code = asyncio.run(main())
    except (ValueError, OSError, ScanError) as exc:
        TextReporter(use_color="--no-color" not in sys.argv and sys.stderr.isatty()).diagnostic(
            Severity.ERROR, "analysis.incomplete", f"Analysis incomplete: {exc}", sys.stderr
        )
        exit_code = 1
    return exit_code
