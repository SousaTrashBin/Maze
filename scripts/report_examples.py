"""Generate all report views from captured static fixtures, without target execution."""

import argparse
import asyncio
from pathlib import Path

from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.ingestion import build_application_model
from orchestrator.pipeline.models import Pillar
from orchestrator.pipeline.policy import DecisionPolicy
from orchestrator.pipeline.reporting import write_report
from orchestrator.reporting.grouping import ReportView

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"


async def generate(output: Path) -> None:
    for name, fixture in (
        ("clean", "labeled/integrations/spring-aligned-clean"),
        ("rest", "labeled/cross-service/quarkus-request-dto-mismatch"),
        ("grpc", "labeled/grpc-broken"),
    ):
        model = await build_application_model(FIXTURES / fixture)
        reports = tuple([await analyze(model, pillar) for pillar in Pillar])
        decision = DecisionPolicy().evaluate(reports)
        for view in ReportView:
            write_report(
                reports,
                decision,
                output / name / view.value,
                target_name=name,
                tool_versions=model.tool_versions,
                view=view,
            )
    (output / "README.md").write_text(
        "# Static report examples\n\n"
        "Each fixture is captured once and shown in overview, detailed and debug views. "
        "Every view retains the same JSON findings and CI decision. "
        "These source fixtures are regression evidence, not runtime ground truth.\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "reports/presentation-examples")
    args = parser.parse_args()
    output = args.output.resolve()
    if output.is_relative_to(FIXTURES):
        parser.error("Example output must be outside source fixtures")
    output.mkdir(parents=True, exist_ok=True)
    asyncio.run(generate(output))


if __name__ == "__main__":
    main()
