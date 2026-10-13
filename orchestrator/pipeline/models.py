"""Typed pillar reports and policy outcomes with versioned JSON boundaries."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from orchestrator.core.analysis.settings import LogicalAnalysisSettings
from orchestrator.core.results import AnalysisReport

PILLAR_REPORT_SCHEMA_VERSION = 4


class Pillar(StrEnum):
    LOGICAL = "logical"
    SECURITY = "security"
    ENERGY = "energy"


class PillarStatus(StrEnum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    INCOMPLETE = "INCOMPLETE"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"


@dataclass(frozen=True, slots=True)
class PillarReport:
    pillar: Pillar
    status: PillarStatus
    source_fingerprint: str
    rule_fingerprint: str
    analysis: AnalysisReport | None = None
    reason: str | None = None
    affected_services: tuple[str, ...] = ()
    baseline_fingerprint: str | None = None
    sample: str = "local"
    source_revision: str = "local"
    analysis_settings: LogicalAnalysisSettings | None = None
    preparation_fingerprint: str | None = None
    deployment_context_name: str | None = None
    deployment_context_fingerprint: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": PILLAR_REPORT_SCHEMA_VERSION,
            "sample": self.sample,
            "source_revision": self.source_revision,
            "pillar": self.pillar.value,
            "status": self.status.value,
            "source_fingerprint": self.source_fingerprint,
            "rule_fingerprint": self.rule_fingerprint,
            "baseline_fingerprint": self.baseline_fingerprint,
            "preparation_fingerprint": self.preparation_fingerprint,
            "deployment_context_name": self.deployment_context_name,
            "deployment_context_fingerprint": self.deployment_context_fingerprint,
            "affected_services": list(self.affected_services),
            "reason": self.reason,
            "errors": self.analysis.error_count if self.analysis else None,
            "warnings": self.analysis.warning_count if self.analysis else None,
            "results": [r.to_dict() for r in self.analysis.results] if self.analysis else [],
            "metrics": None,
            "analysis_settings": self.analysis_settings.to_dict()
            if self.analysis_settings
            else None,
            "settings_fingerprint": self.analysis_settings.fingerprint
            if self.analysis_settings
            else None,
            "logical_scope": self.analysis.scope.value
            if self.analysis and self.analysis.scope
            else None,
            "coverage_complete": (
                not any(
                    r.coverage or r.skipped_reason is not None or r.failure_reason is not None
                    for r in self.analysis.results
                )
            )
            if self.analysis
            else False,
        }


@dataclass(frozen=True, slots=True)
class GateDecision:
    allowed: bool
    coverage: tuple[Pillar, ...]
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "coverage": [p.value for p in self.coverage],
            "reasons": list(self.reasons),
        }
