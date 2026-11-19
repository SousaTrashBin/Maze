"""Write the energy profile's per-service inventory of one source tree as JSON, for audits.

Usage: python -m scripts.energy_inventory TARGET OUTPUT.json
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from orchestrator.core.energy.profile import inventory
from orchestrator.energy_analysis.analyzer import candidate_flow
from orchestrator.pipeline.ingestion import build_application_model


async def main(target: Path, output: Path) -> None:
    model = await build_application_model(target.resolve(), None)
    if model.ingestion_failures:
        # An empty inventory after failed extraction would read as "nothing found".
        raise SystemExit("Extraction failed: " + "; ".join(model.ingestion_failures))
    output.write_text(json.dumps(inventory(candidate_flow(model)), indent=1, sort_keys=True) + "\n")


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), Path(sys.argv[2])))
