"""Versioned effective logical settings shared by analysis and decision policy."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from orchestrator.core.results import LogicalScope

ANALYSIS_SETTINGS_SCHEMA_VERSION = 1


@dataclass(frozen=True, slots=True)
class LogicalAnalysisSettings:
    chain_length: int = 4
    hub_degree: int = 5
    scope: LogicalScope = LogicalScope.MICROSERVICE_CORE

    def __post_init__(self) -> None:
        for name, minimum in (("chain_length", 2), ("hub_degree", 1)):
            value = getattr(self, name)
            if type(value) is not int or value < minimum:
                raise ValueError(f"{name} must be an integer of at least {minimum}")
        if not isinstance(self.scope, LogicalScope):
            raise ValueError("Logical analysis scope must be a LogicalScope")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": ANALYSIS_SETTINGS_SCHEMA_VERSION,
            "chain_length": self.chain_length,
            "hub_degree": self.hub_degree,
            "logical_scope": self.scope.value,
        }

    @classmethod
    def from_dict(cls, value: object) -> LogicalAnalysisSettings:
        if not isinstance(value, Mapping) or set(value) != {
            "schema_version",
            "chain_length",
            "hub_degree",
            "logical_scope",
        }:
            raise ValueError("Missing or invalid analysis settings; regenerate analysis reports")
        version = value["schema_version"]
        if type(version) is not int or version != ANALYSIS_SETTINGS_SCHEMA_VERSION:
            raise ValueError("Unsupported analysis settings schema; regenerate analysis reports")
        scope = value["logical_scope"]
        if not isinstance(scope, str):
            raise ValueError("Logical analysis scope must be a string")
        return cls(value["chain_length"], value["hub_degree"], LogicalScope(scope))

    @property
    def fingerprint(self) -> str:
        canonical = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()
