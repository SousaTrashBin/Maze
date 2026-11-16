"""Explicit, bounded extraction capabilities; source presence is not proof of coverage."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from orchestrator.core.coverage import CoverageIssue, CoverageReason

if TYPE_CHECKING:
    from orchestrator.core.discovery.services import Service


class CapabilityStatus(StrEnum):
    BOUNDED = "BOUNDED"
    UNSUPPORTED = "UNSUPPORTED"
    NOT_APPLICABLE = "NOT_APPLICABLE"


@dataclass(frozen=True, slots=True)
class ExtractionCapability:
    service: str
    check_id: str
    adapter: str
    status: CapabilityStatus
    detail: str

    def __post_init__(self) -> None:
        if not isinstance(self.status, CapabilityStatus):
            raise ValueError("Invalid extraction capability status")
        if not all(
            isinstance(v, str) and v
            for v in (self.service, self.check_id, self.adapter, self.detail)
        ):
            raise ValueError("Extraction capability fields must be non-empty strings")

    def to_dict(self) -> dict[str, str]:
        return {
            "service": self.service,
            "check_id": self.check_id,
            "adapter": self.adapter,
            "status": self.status.value,
            "detail": self.detail,
        }


_SOURCE_LANGUAGES = {
    ".java": "Java",
    ".conf": "Nginx",
    ".kt": "Kotlin",
    ".scala": "Scala",
    ".py": "Python",
    ".go": "Go",
    ".rs": "Rust",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".mts": "TypeScript",
    ".cts": "TypeScript",
    ".cs": "C#",
}
EXTRACTION_CHECK_IDS = (
    "contract.rest_compatibility",
    "contract.api_versioning",
    "contract.controller_layering",
    "contract.json_validation",
    "graph.cyclic_dependency",
    "graph.message_chains",
    "graph.hublike_dependency",
    "graph.chatty_calls",
)


def extraction_capabilities(
    target: Path,
    services: tuple[Service, ...],
    *,
    source_files: Iterable[str] | None = None,
) -> tuple[tuple[ExtractionCapability, ...], tuple[CoverageIssue, ...]]:
    """Inventory source languages per owned service without executing source.

    BOUNDED records an applicable adapter, not exhaustive construct coverage.
    Unsupported owned source contributes a gap even alongside supported Java.
    """
    from orchestrator.core.discovery.services import ignored, owner

    sources: dict[str, dict[str, str]] = {s.name: {} for s in services}
    files = (
        (target / name for name in source_files) if source_files is not None else target.rglob("*")
    )
    for file in sorted(files):
        if file.suffix not in _SOURCE_LANGUAGES or not file.is_file():
            continue
        relative = file.relative_to(target)
        if ignored(relative.parts[:-1]):
            continue
        if file.suffix == ".conf" and "proxy_pass" not in file.read_text(encoding="utf-8"):
            continue
        service = owner(relative.as_posix(), services)
        if service is not None:
            sources[service].setdefault(_SOURCE_LANGUAGES[file.suffix], relative.as_posix())
    capabilities = []
    coverage = []
    for service, languages in sources.items():
        for language, source_file in languages.items():
            if language != "Java":
                coverage.append(
                    CoverageIssue(
                        CoverageReason.UNSUPPORTED_SOURCE,
                        source_file,
                        1,
                        "Python has bounded urllib destination evidence only; provider, payload, API-versioning and messaging adapters are unsupported."
                        if language == "Python"
                        else "Nginx has bounded proxy_pass destination evidence only; provider, payload, API-versioning and messaging adapters are unsupported."
                        if language == "Nginx"
                        else f"{language} service source has no HTTP/messaging source extractor; cross-service providers, calls, payloads and API versioning are not checked.",
                    )
                )
        status = (
            CapabilityStatus.BOUNDED
            if "Java" in languages
            else CapabilityStatus.UNSUPPORTED
            if languages
            else CapabilityStatus.NOT_APPLICABLE
        )
        detail = (
            "Spring/Quarkus Java HTTP and Kafka declarations are modeled within documented bounds; unsupported constructs may remain."
            if status is CapabilityStatus.BOUNDED
            else f"No contract/provider/payload/API-versioning/messaging adapter models {', '.join(sorted(languages))}; Python urllib endpoint evidence, when present, does not imply contract support."
            if languages
            else "No supported source files were found; provider, payload, API-versioning and messaging adapters are unavailable; configuration-only dependencies may still be analyzed."
        )
        for check_id in EXTRACTION_CHECK_IDS:
            capabilities.append(
                ExtractionCapability(service, check_id, "java-source", status, detail)
            )
    return tuple(capabilities), tuple(coverage)
