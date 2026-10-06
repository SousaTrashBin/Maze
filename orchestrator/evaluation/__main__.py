"""Run hand-labeled cases without compiling or executing sample applications."""

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
from time import perf_counter
from typing import Any

from orchestrator.core.toolchain import ROOT, tool_versions
from orchestrator.logical_analysis.contract_analysis.grpc_compatibility import (
    GrpcCompatibilityValidator,
)
from orchestrator.logical_analysis.contract_analysis.rest_compatibility import (
    RestCompatibilityValidator,
)
from orchestrator.pipeline.preparation import fingerprint


async def evaluate(manifest: Path) -> dict[str, Any]:
    labels = json.loads(manifest.read_text())
    if labels.get("schema_version") != 1 or not labels.get("cases"):
        raise ValueError("A versioned non-empty evaluation manifest is required")
    rows = []
    totals = {
        "true_positive": 0,
        "false_positive": 0,
        "false_negative": 0,
        "true_negative_cases": 0,
        "unevaluated_cases": 0,
    }
    for case in labels["cases"]:
        target = (manifest.parent / case["target"]).resolve()
        if not target.is_relative_to(manifest.parent.resolve()) or not target.is_dir():
            raise ValueError("Evaluation target must be inside the dataset")
        detector = {"rest": RestCompatibilityValidator, "grpc": GrpcCompatibilityValidator}[
            case["detector"]
        ]()
        started = perf_counter()
        result = await detector.validate(target)
        seconds = perf_counter() - started
        if result.failure_reason:
            raise ValueError(f"Detector incomplete: {result.failure_reason}")
        expected = list(case["expected_issues"])
        actual = [v.issue for v in result.violations]
        remaining = list(actual)
        matched = 0
        for issue in expected:
            candidate = next((i for i, value in enumerate(remaining) if issue == value), None)
            if candidate is not None:
                remaining.pop(candidate)
                matched += 1
        counts = {
            "true_positive": matched,
            "false_positive": len(remaining),
            "false_negative": len(expected) - matched,
            "true_negative_cases": int(
                not expected and not actual and not result.coverage and not result.skipped_reason
            ),
            "unevaluated_cases": int(bool(result.coverage or result.skipped_reason)),
        }
        for key, value in counts.items():
            totals[key] += value
        rows.append(
            {
                "id": case["id"],
                "source_fingerprint": fingerprint(target),
                "detector": case["detector"],
                "counts": counts,
                "elapsed_seconds": seconds,
                "actual_issues": actual,
                "coverage": [c.to_dict() for c in result.coverage],
            }
        )
    tp, fp, fn = totals["true_positive"], totals["false_positive"], totals["false_negative"]
    return {
        "schema_version": 1,
        "toolchain": dict(tool_versions()),
        "manifest_fingerprint": hashlib.sha256(manifest.read_bytes()).hexdigest(),
        "detector_fingerprint": hashlib.sha256(
            b"".join(
                p.read_bytes()
                for p in (
                    *sorted((Path(__file__).resolve().parents[1]).rglob("*.py")),
                    ROOT / "toolchain.lock.json",
                    ROOT / "tools/java/MazeJavaFacts.java",
                )
            )
        ).hexdigest(),
        "label_provenance": labels["label_provenance"],
        "counts": totals,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "cases": rows,
        "scope": "Synthetic static cases; no dynamic ground truth or general accuracy claim.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = asyncio.run(evaluate(args.manifest))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    return int(
        result["counts"]["false_positive"] > 0
        or result["counts"]["false_negative"] > 0
        or result["counts"]["unevaluated_cases"] > 0
    )


if __name__ == "__main__":
    raise SystemExit(main())
