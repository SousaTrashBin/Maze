"""CI decisions over the current invocation's typed reports."""

from collections.abc import Sequence

from orchestrator.core.analysis.checks import required_check_ids
from orchestrator.core.analysis.settings import LogicalAnalysisSettings
from orchestrator.core.results import AnalysisStatus
from orchestrator.pipeline.models import GateDecision, Pillar, PillarReport, PillarStatus


class DecisionPolicy:
    def __init__(
        self,
        *,
        require_complete_coverage: bool = False,
        expected_settings: LogicalAnalysisSettings | None = None,
    ) -> None:
        self.require_complete_coverage = require_complete_coverage
        self.expected_settings = expected_settings or LogicalAnalysisSettings()

    def evaluate(self, reports: Sequence[PillarReport]) -> GateDecision:
        reasons: list[str] = []
        operational = False
        if len(reports) != len(Pillar) or {r.pillar for r in reports} != set(Pillar):
            return GateDecision(False, (), ("Exactly one report per pillar is required.",), True)
        identities = {
            (
                r.source_fingerprint,
                r.rule_fingerprint,
                r.baseline_fingerprint,
                r.baseline_revision,
                r.source_revision,
            )
            for r in reports
        }
        if len(identities) != 1:
            reasons.append("Pillar reports describe different captured inputs.")
            operational = True
        coverage = tuple(
            r.pillar for r in reports if r.status in {PillarStatus.PASSED, PillarStatus.FAILED}
        )
        logical = next(r for r in reports if r.pillar is Pillar.LOGICAL)
        if logical.analysis is None:
            reasons.append("Logical analysis did not produce results.")
            operational = True
        else:
            checks = [r.check_id for r in logical.analysis.results]
            if (
                len(checks) != len(set(checks))
                or set(checks) != required_check_ids(self.expected_settings.scope)
                or logical.analysis.scope is not self.expected_settings.scope
                or logical.analysis_settings != self.expected_settings
            ):
                reasons.append(
                    "Logical results do not match the selected check inventory/settings."
                )
                operational = True
            failed = any(r.status is AnalysisStatus.INCOMPLETE for r in logical.analysis.results)
            if failed or logical.status is PillarStatus.INCOMPLETE:
                reasons.append(logical.reason or "Logical analysis is incomplete.")
                operational = True
            elif logical.status is PillarStatus.NOT_IMPLEMENTED:
                reasons.append("Logical analysis is unavailable.")
                operational = True
            elif logical.analysis.error_count:
                reasons.append("Logical errors block CI.")
                if logical.status is not PillarStatus.FAILED:
                    reasons.append("Logical status contradicts its results.")
                    operational = True
            elif logical.status is PillarStatus.FAILED:
                reasons.append("Logical status contradicts its results.")
                operational = True
            if self.require_complete_coverage and not logical.coverage_complete:
                reasons.append(
                    "Complete logical coverage is required; gaps or skipped checks remain."
                )
        for report in reports:
            # Energy is report-only: its work deltas never block or fail a decision.
            if report.pillar in {Pillar.LOGICAL, Pillar.ENERGY}:
                continue
            if report.status is not PillarStatus.NOT_IMPLEMENTED or report.analysis is not None:
                reasons.append(f"{report.pillar.value} has no implemented analyzer.")
                operational = True
        return GateDecision(not reasons, coverage, tuple(reasons), operational)
