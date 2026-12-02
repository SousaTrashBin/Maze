"""Write MAZE's static per-operation work profiles as Schema v1 JSON for snapshot calibration.

Usage: python -m scripts.energy_profiles TARGET OUTPUT.json
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from orchestrator.core.energy.calibration import serialize_profiles
from orchestrator.core.energy.profile import operation_profiles
from orchestrator.energy_analysis.analyzer import candidate_flow
from orchestrator.pipeline.ingestion import build_application_model


async def main(target: Path, output: Path) -> None:
    model = await build_application_model(target.resolve(), None)
    if model.ingestion_failures:
        # An empty profile set after failed extraction would calibrate against zero work.
        raise SystemExit("Extraction failed: " + "; ".join(model.ingestion_failures))
    payload = serialize_profiles(operation_profiles(candidate_flow(model)))
    output.write_text(json.dumps(payload, indent=1, sort_keys=True) + "\n")


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), Path(sys.argv[2])))
