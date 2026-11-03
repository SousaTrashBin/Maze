"""Typed reports from one captured application and their CI decision."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from orchestrator.core.analysis.settings import LogicalAnalysisSettings
from orchestrator.core.results import AnalysisReport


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
    baseline_fingerprint: str | None = None
    source_revision: str = "unavailable"
    analysis_settings: LogicalAnalysisSettings | None = None
    application_inventory: tuple[str, ...] = ()

    @property
    def analysis_complete(self) -> bool:
        return self.analysis is not None and self.status in {
            PillarStatus.PASSED,
            PillarStatus.FAILED,
        }

    @property
    def coverage_complete(self) -> bool:
        return self.analysis is not None and not any(
            r.coverage or r.skipped_reason or r.failure_reason for r in self.analysis.results
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "pillar": self.pillar.value,
            "status": self.status.value,
            "source_fingerprint": self.source_fingerprint,
            "rule_fingerprint": self.rule_fingerprint,
            "baseline_fingerprint": self.baseline_fingerprint,
            "source_revision": self.source_revision,
            "application_inventory": list(self.application_inventory),
            "reason": self.reason,
            "errors": self.analysis.error_count if self.analysis else None,
            "warnings": self.analysis.warning_count if self.analysis else None,
            "results": [r.to_dict() for r in self.analysis.results] if self.analysis else [],
            "metrics": None,
            "analysis_settings": self.analysis_settings.to_dict()
            if self.analysis_settings
            else None,
            "logical_scope": self.analysis.scope.value
            if self.analysis and self.analysis.scope
            else None,
            "coverage_complete": self.coverage_complete,
        }


@dataclass(frozen=True, slots=True)
class GateDecision:
    allowed: bool
    coverage: tuple[Pillar, ...]
    reasons: tuple[str, ...]
    operational_failure: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "coverage": [p.value for p in self.coverage],
            "reasons": list(self.reasons),
            "operational_failure": self.operational_failure,
        }
