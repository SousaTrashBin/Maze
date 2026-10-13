"""Generate reproducible presentation examples from isolated, labeled static fixtures.

Run: uv run python -m scripts.report_examples --output reports/presentation-examples
These are synthetic source fixtures, not runtime ground truth. No target executes.
"""

import argparse
import asyncio
import shutil
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from rich.console import Console
from rich.text import Text

from orchestrator.core.analysis.base_validator import BaseValidator
from orchestrator.core.analysis.runner import run_validators
from orchestrator.core.results import AnalysisReport, AnalysisStatus, ValidationResult
from orchestrator.logical_analysis.contract_analysis.buf_compatibility import (
    BufCompatibilityValidator,
)
from orchestrator.logical_analysis.contract_analysis.openapi_diff import OpenApiDiffValidator
from orchestrator.logical_analysis.contract_analysis.rest_compatibility import (
    RestCompatibilityValidator,
)
from orchestrator.logical_analysis.graph_analysis.cyclic_dependency import CyclicDependencyValidator
from orchestrator.logical_analysis.infra_analysis.shared_persistency import (
    SharedPersistencyValidator,
)
from orchestrator.pipeline.models import Pillar, PillarReport, PillarStatus
from orchestrator.pipeline.reporting import render_pillar, write_pillar

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests/fixtures"


async def save_example(
    name: str,
    target: Path,
    validator: BaseValidator,
    output: Path,
) -> None:
    analysis: AnalysisReport = await run_validators((validator,), target)
    if any(result.status is AnalysisStatus.INCOMPLETE for result in analysis.results):
        raise RuntimeError(
            f"Example scan incomplete: {name}: {[r.failure_reason for r in analysis.results]}"
        )
    report = PillarReport(
        Pillar.LOGICAL,
        PillarStatus.FAILED if analysis.exit_code else PillarStatus.PASSED,
        "fixture",
        "fixture",
        analysis,
        sample=name,
        source_revision="synthetic-fixture",
    )
    save_report(name, report, output, source_root=target)


def save_report(
    name: str,
    report: PillarReport,
    output: Path,
    *,
    source_root: Path | None = None,
) -> None:
    directory = output / name
    write_pillar(report, directory, source_root=source_root)
    # Recorded pre-change overviews are fixtures, not another renderer to maintain.
    before = ROOT / "examples/reporting/before" / f"{name}.txt"
    if before.is_file():
        (directory / "before.txt").write_text(before.read_text())
    colored = StringIO()
    render_pillar(report, source_root=source_root, stream=colored, use_color=True)
    preview = Console(
        file=StringIO(),
        record=True,
        width=88,
        height=24,
        force_terminal=True,
        color_system="standard",
    )
    preview.print(Text.from_ansi(colored.getvalue()), soft_wrap=True)
    preview.save_svg(str(directory / "terminal.svg"), title=f"MAZE · {name} · synthetic fixture")


async def generate(output: Path) -> None:
    with TemporaryDirectory(prefix="maze-report-examples-") as temporary:
        root = Path(temporary).resolve()
        cases: tuple[tuple[str, Path, BaseValidator], ...] = (
            ("grpc", FIXTURES / "labeled/grpc-broken", BufCompatibilityValidator()),
            (
                "rest",
                FIXTURES / "labeled/cross-service/quarkus-request-dto-mismatch",
                RestCompatibilityValidator(),
            ),
            (
                "rest-response",
                FIXTURES / "labeled/cross-service/quarkus-rest-mixed-response",
                RestCompatibilityValidator(),
            ),
            (
                "database",
                FIXTURES / "labeled/cross-service/database-shared",
                SharedPersistencyValidator(),
            ),
        )
        cases += (
            ("sqlite", ROOT / "examples/reporting/sqlite", SharedPersistencyValidator()),
            (
                "topology",
                FIXTURES / "labeled/cross-service/http-topology-cycle",
                CyclicDependencyValidator(),
            ),
            (
                "clean",
                FIXTURES / "labeled/cross-service/spring-rest-clean",
                RestCompatibilityValidator(),
            ),
            (
                "incomplete",
                FIXTURES / "labeled/cross-service/rest-unresolved-response",
                RestCompatibilityValidator(),
            ),
        )
        for name, source, validator in cases:
            target = root / name
            shutil.copytree(source, target)
            if name == "grpc":
                # An explicit fixture variant adds another independent field change.
                for service, field_type in (("consumer", "int32"), ("producer", "string")):
                    path = target / service / "shop.proto"
                    path.write_text(
                        path.read_text().replace("count = 1;", f"count = 1; {field_type} size = 2;")
                    )
            await save_example(name, target, validator, output)
        target = root / "openapi"
        shutil.copytree(FIXTURES / "microservices", target)
        (target / "orders/src/main/resources/openapi.yaml").write_text(
            "openapi: 3.0.3\ninfo: {title: Orders, version: 2.0.0}\npaths: {}\n"
        )
        await save_example(
            "openapi",
            target,
            OpenApiDiffValidator(FIXTURES / "openapi/baseline"),
            output,
        )
    # Explicit synthetic diagnostics exercise unavailable tooling without turning a
    # machine's installation state into an unpredictable example-generation failure.
    failure = AnalysisReport(
        (
            ValidationResult(
                validator_name="REST consumer compatibility",
                check_id="contract.rest_compatibility",
                failure_reason="Synthetic demonstration: scanner unavailable.",
            ),
            ValidationResult(
                validator_name="OpenAPI evolution",
                check_id="contract.openapi_diff",
                skipped_reason="No baseline provided; compatibility was not checked.",
            ),
        )
    )
    save_report(
        "failure",
        PillarReport(
            Pillar.LOGICAL,
            PillarStatus.INCOMPLETE,
            "fixture",
            "fixture",
            failure,
            sample="failure",
            source_revision="synthetic-fixture",
        ),
        output,
    )
    for pillar in (Pillar.SECURITY, Pillar.ENERGY):
        save_report(
            pillar.value,
            PillarReport(
                pillar,
                PillarStatus.NOT_IMPLEMENTED,
                "fixture",
                "fixture",
                reason=f"{pillar.value.title()} analyzer is not implemented; no {'score' if pillar is Pillar.SECURITY else 'estimate'} is available.",
                sample=pillar.value,
                source_revision="synthetic-fixture",
            ),
            output,
        )
    (output / "README.md").write_text(
        "# Static fixture report examples\n\n"
        "Synthetic source evidence, not runtime ground truth. Reproduce with "
        "`uv run python -m scripts.report_examples --output reports/presentation-examples`.\n\n"
        "gRPC uses labeled/grpc-broken plus a second mismatched Reply field (size #2). "
        "REST and database use their named labeled cross-service fixtures unchanged. "
        "OpenAPI uses microservices with the orders paths removed against openapi/baseline.\n\n"
        "Clean and incomplete use spring-rest-clean and rest-unresolved-response unchanged. "
        "Failure contains explicitly synthetic failure/skip diagnostics. Security and energy "
        "show the current NOT_IMPLEMENTED placeholders with null metrics.\n\n"
        "The nine original cases retain before.txt (recorded pre-change overview). "
        "The newer SQLite, topology and scalar REST response cases have no historical snapshot. "
        "Each directory contains report.txt (overview), "
        "detailed.txt, debug.txt, lossless report.json, expandable summary.md and terminal.svg (color preview). "
        "Partial inventories here illustrate selected checks; they are not complete pillar inputs to the gate.\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "reports/presentation-examples")
    args = parser.parse_args()
    output = args.output.resolve()
    if output.is_relative_to(FIXTURES):
        parser.error("Example output must be outside source fixtures")
    asyncio.run(generate(output))


if __name__ == "__main__":
    main()
