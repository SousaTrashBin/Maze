"""Typed results and detector identities for the microFreshener pilot."""

from dataclasses import dataclass

from orchestrator.core.results import ValidationResult

CHECK_ID = "research.microfreshener.shared_persistency"
DETECTOR = "shared-persistency"
SKIPPED_DETECTORS = (
    (
        "endpoint_based",
        "Dynamic-discovery presence or absence is unknown for MAZE call declarations.",
    ),
    (
        "no_api_gateway",
        "Public ingress and gateway mediation are not established by a destination mapping.",
    ),
    ("multiple_services_in_one_container", "Actual process/container co-hosting is not extracted."),
    (
        "single_layer_teams",
        "Reviewed team ownership and layer assignments are unavailable; upstream baseline tests also fail.",
    ),
    ("tightly_coupled_teams", "Reviewed team membership is unavailable."),
    ("shared_bounded_context", "Reviewed team and bounded-context ownership is unavailable."),
    ("esb_misuse", "Upstream detector selection lists this smell but does not implement it."),
)


@dataclass(frozen=True, slots=True)
class RefactoringSuggestion:
    subject: str
    name: str
    description: str
    detector: str = "shared-persistency"

    def to_dict(self) -> dict[str, str]:
        return {
            "subject": self.subject,
            "name": self.name,
            "description": self.description,
            "detector": self.detector,
        }


@dataclass(frozen=True, slots=True)
class MicroFreshenerAnalysis:
    results: tuple[ValidationResult, ...]

    @property
    def result(self) -> ValidationResult:
        return self.results[0]

    evidence_fingerprint: str
    engine_revision: str
    installation_fingerprint: str
    suggestions: tuple[RefactoringSuggestion, ...]
