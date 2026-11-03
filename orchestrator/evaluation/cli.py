"""Run hand-labeled cases without compiling or executing sample applications."""

import argparse
import asyncio
import json
from pathlib import Path

from orchestrator.evaluation.static.engine import evaluate


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.output.resolve().is_relative_to(args.manifest.parent.resolve()):
        parser.error("Evaluation output must be outside the dataset")
    result = asyncio.run(evaluate(args.manifest))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    return int(
        any(
            result["recovery_counts"][key]
            for key in (
                "extra_edges",
                "missed_edges",
                "extra_unresolved",
                "missed_unresolved",
                "incomplete_cases",
            )
        )
        or result["counts"]["false_positive"] > 0
        or result["counts"]["false_negative"] > 0
        or result["counts"]["unevaluated_cases"] > 0
        or result["counts"]["missing_coverage"] > 0
        or result["counts"]["unexpected_coverage"] > 0
    )


if __name__ == "__main__":
    raise SystemExit(main())
