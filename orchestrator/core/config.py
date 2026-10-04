"""Read default configuration without guessing active profiles or conflicting values."""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

from orchestrator.core.base_validator import TargetPath

CONFIG_NAMES = frozenset(
    {
        "application.properties",
        "application.yml",
        "application.yaml",
        "bootstrap.properties",
        "bootstrap.yml",
        "bootstrap.yaml",
    }
)
IGNORED_DIRECTORIES = frozenset(
    {"test", "tests", "target", "build", ".git", ".github", ".venv", "node_modules"}
)
PROPERTY_ASSIGNMENT = re.compile(r"\s*([^:=\s]+)\s*[:=]\s*(.*)")


def _flatten(data: Any, prefix: str = "") -> Iterator[tuple[str, str]]:
    if not isinstance(data, dict):
        return
    for key, value in data.items():
        name = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            yield from _flatten(value, name)
        elif value is not None and not isinstance(value, list):
            yield name, str(value)


def _property_pairs(text: str) -> Iterator[tuple[str, str]]:
    for line in text.splitlines():
        if line.lstrip().startswith(("#", "!")):
            continue
        match = PROPERTY_ASSIGNMENT.match(line)
        if match:
            yield match[1], match[2]


def _yaml_pairs(text: str) -> Iterator[tuple[str, str]]:
    for document in yaml.safe_load_all(text):
        entries = dict(_flatten(document))
        if "spring.config.activate.on-profile" not in entries and "spring.profiles" not in entries:
            yield from entries.items()


def read_config(directory: TargetPath) -> dict[str, str]:
    directory = Path(directory)
    values: dict[str, set[str]] = {}
    for path in sorted(directory.rglob("*")):
        if any(part in IGNORED_DIRECTORIES for part in path.relative_to(directory).parts):
            continue
        if path.name not in CONFIG_NAMES:
            continue
        text = path.read_text(encoding="utf-8")
        pairs = _property_pairs(text) if path.suffix == ".properties" else _yaml_pairs(text)
        for key, value in pairs:
            values.setdefault(key, set()).add(value)
    return {key: next(iter(options)) for key, options in values.items() if len(options) == 1}
