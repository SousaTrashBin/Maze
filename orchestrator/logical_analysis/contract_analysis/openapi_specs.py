"""Loading and basic validation of existing JSON/YAML specifications."""

import json
from pathlib import Path
from typing import Any

import yaml

from orchestrator.core.base_validator import TargetPath
from orchestrator.core.cache import CURRENT_EXTRACTION
from orchestrator.core.services import discover_services, owner

NAMES = {
    "openapi.json",
    "swagger.json",
    "openapi.yaml",
    "openapi.yml",
    "swagger.yaml",
    "swagger.yml",
}


class OpenApiSpecRepository:
    def load(self, directory: TargetPath) -> dict[str, dict[str, Any]]:
        directory = Path(directory).resolve()
        cache = CURRENT_EXTRACTION.get()
        if cache is not None and directory in cache.specs:
            return cache.specs[directory]
        services = discover_services(directory)
        specs = {}
        for path in sorted(Path(directory).rglob("*")):
            rel = path.relative_to(directory)
            if any(
                p in {".git", ".github", "node_modules", ".venv", "tests", "test"}
                for p in rel.parts
            ):
                continue
            if path.name.lower() not in NAMES:
                continue
            service = owner(rel.as_posix(), services) or (
                rel.parts[0] if len(rel.parts) > 1 else "."
            )
            data = (
                json.loads(path.read_text())
                if path.suffix == ".json"
                else yaml.safe_load(path.read_text())
            )
            if not isinstance(data, dict) or not isinstance(data.get("paths"), dict):
                raise ValueError(f"Invalid OpenAPI document: {rel}")
            if not str(data.get("openapi", "")).startswith("3."):
                raise ValueError(f"Only OpenAPI 3.x compatibility is supported: {rel}")
            if service in specs and specs[service] != data:
                raise ValueError(
                    f"Multiple differing specifications for {service}; select one contract per service."
                )
            specs[service] = data
        if cache is not None:
            cache.specs[directory] = specs
        return specs
