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
    scope: LogicalScope = LogicalScope.CORE_AND_SUPPORTING_CHECKS
    single_application: bool = False

    def __post_init__(self) -> None:
        for name, minimum in (("chain_length", 2), ("hub_degree", 1)):
            value = getattr(self, name)
            if type(value) is not int or value < minimum:
                raise ValueError(f"{name} must be an integer of at least {minimum}")
        if not isinstance(self.scope, LogicalScope):
            raise ValueError("Logical analysis scope must be a LogicalScope")
        if type(self.single_application) is not bool:
            raise ValueError("single_application must be a boolean")

    def to_dict(self) -> dict[str, Any]:
        value = {
            "schema_version": 2 if self.single_application else ANALYSIS_SETTINGS_SCHEMA_VERSION,
            "chain_length": self.chain_length,
            "hub_degree": self.hub_degree,
            "logical_scope": self.scope.value,
        }
        if self.single_application:
            value["single_application"] = True
        return value

    @classmethod
    def from_dict(cls, value: object) -> LogicalAnalysisSettings:
        keys = {
            "schema_version",
            "chain_length",
            "hub_degree",
            "logical_scope",
        }
        if not isinstance(value, Mapping) or set(value) not in (
            keys,
            keys | {"single_application"},
        ):
            raise ValueError("Missing or invalid analysis settings; regenerate analysis reports")
        version = value["schema_version"]
        if type(version) is not int or version not in {ANALYSIS_SETTINGS_SCHEMA_VERSION, 2}:
            raise ValueError("Unsupported analysis settings schema; regenerate analysis reports")
        single = version == 2
        if (
            single
            and value.get("single_application") is not True
            or not single
            and set(value) != keys
        ):
            raise ValueError("Invalid single-application analysis settings")
        scope = value["logical_scope"]
        if not isinstance(scope, str):
            raise ValueError("Logical analysis scope must be a string")
        return cls(value["chain_length"], value["hub_degree"], LogicalScope(scope), single)

    @property
    def fingerprint(self) -> str:
        canonical = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()
