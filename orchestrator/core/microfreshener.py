"""Selected upstream smell engines consume MAZE facts, never target applications."""

import json
import tempfile
from pathlib import Path

from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.databases import DatabaseExtraction
from orchestrator.core.microfreshener_protocol import build_evidence, decode_result
from orchestrator.core.microfreshener_types import CHECK_ID as CHECK_ID
from orchestrator.core.microfreshener_types import DETECTOR as DETECTOR
from orchestrator.core.microfreshener_types import SKIPPED_DETECTORS as SKIPPED_DETECTORS
from orchestrator.core.microfreshener_types import MicroFreshenerAnalysis as MicroFreshenerAnalysis
from orchestrator.core.microfreshener_types import RefactoringSuggestion as RefactoringSuggestion
from orchestrator.core.models import ValidationResult
from orchestrator.core.resilience import ClientResilience
from orchestrator.core.scanner import ScanError
from orchestrator.core.services import Service
from orchestrator.core.toolchain import TOOLS, run_tool, source_tool_identity, tool_versions
from orchestrator.core.topology import ServiceCall


async def analyze_microfreshener(
    databases: DatabaseExtraction,
    services: tuple[Service, ...],
    calls: tuple[ServiceCall, ...],
    preparation_fingerprint: str,
    resilience: tuple[ClientResilience, ...] = (),
    detectors: tuple[str, ...] = (DETECTOR,),
) -> MicroFreshenerAnalysis:
    evidence = build_evidence(
        databases, services, calls, preparation_fingerprint, resilience, detectors
    )
    identity = evidence.fingerprint
    envelope = {"schema_version": 2, "evidence_fingerprint": identity, "model": evidence.model}
    installation_identity = source_tool_identity(TOOLS / "microfreshener")
    with tempfile.TemporaryDirectory(prefix="maze-microfreshener-") as directory:
        path = Path(directory) / "evidence.json"
        path.write_text(json.dumps(envelope))
        output = await run_tool(
            "microfreshener",
            "--input",
            str(path),
            *(arg for detector in detectors for arg in ("--detector", detector)),
            cwd=Path(directory),
        )
    if source_tool_identity(TOOLS / "microfreshener") != installation_identity:
        raise ScanError("microFreshener installation changed during analysis")
    findings, wobbly_findings, suggestions = decode_result(output, evidence, databases, detectors)
    wobbly_coverage = [
        CoverageIssue(
            CoverageReason.UNSUPPORTED,
            "MAZE direct-client model",
            0,
            "Direct declarations do not prove invocation or full call-path protection; caller wrappers, programmatic clients and unsupported frameworks remain outside this detector's evidence.",
        )
    ]
    for fact in resilience:
        if fact.destination is None:
            wobbly_coverage.append(
                CoverageIssue(
                    CoverageReason.DYNAMIC_DESTINATION,
                    fact.file,
                    fact.line,
                    "External or unresolved destination is outside the internal wobbly model.",
                    fact.column,
                    fact.operation,
                )
            )
        for detail in fact.coverage:
            wobbly_coverage.append(
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    fact.file,
                    fact.line,
                    detail,
                    fact.column,
                    fact.operation,
                )
            )
    for call in calls:
        if call.destination is None:
            wobbly_coverage.append(
                CoverageIssue(
                    CoverageReason.DYNAMIC_DESTINATION,
                    call.file.as_posix(),
                    call.line,
                    "External or unresolved call destination is outside the internal wobbly model.",
                )
            )
    for _key, call in sorted(evidence.generic.items()):
        wobbly_coverage.append(
            CoverageIssue(
                CoverageReason.UNSUPPORTED,
                call.file.as_posix(),
                call.line,
                "No supported method-level protection evidence for this call declaration.",
            )
        )
    results = tuple(
        ValidationResult(
            validator_name="microFreshener: "
            + ("Shared persistence" if detector == DETECTOR else "Wobbly interactions"),
            check_id=CHECK_ID if detector == DETECTOR else "research.microfreshener.wobbly",
            violations=tuple(findings if detector == DETECTOR else wobbly_findings),
            coverage=(
                *databases.coverage,
                CoverageIssue(
                    CoverageReason.UNSUPPORTED,
                    "MAZE database declarations",
                    0,
                    "Database reference extraction is bounded and not profile-effective; deployed connections, schema ownership and complete framework configuration are unknown.",
                ),
            )
            if detector == DETECTOR
            else tuple(wobbly_coverage),
            notes=(
                "Static source declarations and selected evidence do not establish runtime behavior.",
            ),
        )
        for detector in detectors
    )
    return MicroFreshenerAnalysis(
        results,
        identity,
        dict(tool_versions())["microfreshener"],
        installation_identity,
        tuple(suggestions),
    )
