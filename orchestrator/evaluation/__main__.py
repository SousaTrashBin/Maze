"""Run hand-labeled cases without compiling or executing sample applications."""

import argparse
import asyncio
import json
from pathlib import Path

from orchestrator.evaluation.engine import detector_fingerprint as detector_fingerprint
from orchestrator.evaluation.engine import detector_for as detector_for
from orchestrator.evaluation.engine import evaluate as evaluate


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument(
        "--compare-integrations",
        action="store_true",
        help="Compare native, Code2DFD, AutoOAS and combined preparation; preserve bundles beside the output",
    )
    parser.add_argument(
        "--variant",
        action="append",
        choices=("native", "code2dfd", "autooas", "combined"),
        help="Repeat to select integration comparison variants; defaults to all four",
    )
    args = parser.parse_args()
    if args.variant and not args.compare_integrations:
        parser.error("--variant requires --compare-integrations")
    if args.variant and len(set(args.variant)) != len(args.variant):
        parser.error("--variant must not contain duplicates")
    if args.output.resolve().is_relative_to(args.manifest.parent.resolve()):
        parser.error("Evaluation output must be outside the dataset")
    if args.compare_integrations:
        from orchestrator.evaluation.comparison import Variant, compare

        result = asyncio.run(
            compare(
                args.manifest,
                args.output,
                tuple(Variant(v) for v in args.variant) if args.variant else tuple(Variant),
            )
        )
    else:
        result = asyncio.run(evaluate(args.manifest))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    if args.compare_integrations:
        return int(
            any(
                v["counts"]["false_positive"]
                or v["counts"]["false_negative"]
                or v["counts"]["incomplete_cases"]
                or v["recovery_counts"]["extra_edges"]
                or v["recovery_counts"]["missed_edges"]
                or v["recovery_counts"]["extra_unresolved"]
                or v["recovery_counts"]["missed_unresolved"]
                or v["recovery_counts"]["incomplete_cases"]
                for v in result["variants"]
            )
        )
    return int(
        result["counts"]["false_positive"] > 0
        or result["counts"]["false_negative"] > 0
        or result["counts"]["unevaluated_cases"] > 0
        or result["counts"]["missing_coverage"] > 0
        or result["counts"]["unexpected_coverage"] > 0
    )


if __name__ == "__main__":
    raise SystemExit(main())
