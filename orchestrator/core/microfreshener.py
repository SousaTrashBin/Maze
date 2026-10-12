"""Selected upstream smell engines consume MAZE facts, never target applications."""

import hashlib
import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.databases import DatabaseExtraction
from orchestrator.core.models import Severity, ValidationResult, Violation
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.resilience import ClientResilience
from orchestrator.core.rules import RuleId
from orchestrator.core.scanner import ScanError
from orchestrator.core.services import Service
from orchestrator.core.toolchain import TOOLS, run_tool, source_tool_identity, tool_versions
from orchestrator.core.topology import ServiceCall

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


async def analyze_microfreshener(
    databases: DatabaseExtraction,
    services: tuple[Service, ...],
    calls: tuple[ServiceCall, ...],
    preparation_fingerprint: str,
    resilience: tuple[ClientResilience, ...] = (),
    detectors: tuple[str, ...] = (DETECTOR,),
) -> MicroFreshenerAnalysis:
    if (
        not detectors
        or len(set(detectors)) != len(detectors)
        or any(d not in {DETECTOR, "wobbly"} for d in detectors)
    ):
        raise ValueError("Select supported research detectors explicitly")
    service_ids = {
        s.name: f"service-{i}" for i, s in enumerate(sorted(services, key=lambda s: s.name))
    }
    database_ids = {
        identity: "database-" + hashlib.sha256(identity.encode()).hexdigest()
        for identity in sorted({r.identity for r in databases.references})
    }
    owners = {value: key for key, value in service_ids.items()}
    identities = {value: key for key, value in database_ids.items()}
    pairs = set()
    links: list[dict[str, Any]] = []
    operation_facts = {r.evidence_id: r for r in resilience}
    represented = {(r.source, r.destination, r.file, r.declaration_line) for r in resilience}
    for reference in databases.references:
        if reference.service not in service_ids:
            raise ValueError("Database reference has no discovered service owner")
        pairs.add((service_ids[reference.service], database_ids[reference.identity]))
    for source, destination in sorted(pairs):
        links.append(
            dict(
                source=source,
                target=destination,
                type="interaction",
                evidence_id="database-link-"
                + hashlib.sha256(f"{source}:{destination}".encode()).hexdigest(),
                timeout=None,
                circuit_breaker=None,
                dynamic_discovery=None,
            )
        )
    for fact in resilience:
        if (
            fact.source not in service_ids
            or fact.destination is not None
            and fact.destination not in service_ids
        ):
            raise ValueError("Resilience fact has no discovered owner")
        if fact.destination is not None and fact.source != fact.destination:
            links.append(
                dict(
                    source=service_ids[fact.source],
                    target=service_ids[fact.destination],
                    type="interaction",
                    evidence_id=fact.evidence_id,
                    timeout=fact.timeout,
                    circuit_breaker=fact.circuit_breaker,
                    dynamic_discovery=None,
                )
            )
    generic = {}
    for call in calls:
        if (
            call.source not in service_ids
            or call.destination is not None
            and call.destination not in service_ids
        ):
            raise ValueError("Call has no discovered service owner")
        if call.destination is None or call.source == call.destination:
            continue
        if (
            call.source,
            call.destination,
            call.file.as_posix(),
            call.line,
        ) in represented and call.check_id in {"annotated-http-client", "code2dfd.http"}:
            continue
        key = (call.source, call.destination, call.file.as_posix(), call.line)
        generic[key] = call
    for key, call in sorted(generic.items()):
        assert call.destination is not None
        identifier = "unmodeled-" + hashlib.sha256(repr(key).encode()).hexdigest()
        links.append(
            dict(
                source=service_ids[call.source],
                target=service_ids[call.destination],
                type="interaction",
                evidence_id=identifier,
                timeout=None,
                circuit_breaker=None,
                dynamic_discovery=None,
            )
        )
    model = {
        "name": "maze:" + preparation_fingerprint,
        "nodes": [{"name": value, "type": "service"} for value in service_ids.values()]
        + [{"name": value, "type": "datastore"} for value in database_ids.values()],
        "links": links,
    }
    input_links = {link["evidence_id"]: link for link in links}
    expected_coverage = [
        dict(
            detector="wobbly",
            source=link["source"],
            target=link["target"],
            evidence_id=link["evidence_id"],
            unknown=[key for key in ("timeout", "circuit_breaker") if link[key] is None],
        )
        for link in links
        if "wobbly" in detectors
        and link["target"] in owners
        and not any(link[k] is True for k in ("timeout", "circuit_breaker"))
        and any(link[k] is None for k in ("timeout", "circuit_breaker"))
    ]
    identity = hashlib.sha256(
        json.dumps(model, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    envelope = {"schema_version": 2, "evidence_fingerprint": identity, "model": model}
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
    try:
        data: Any = json.loads(output)
        if (
            not isinstance(data, dict)
            or type(data.get("schema_version")) is not int
            or data["schema_version"] != 2
            or data.get("evidence_fingerprint") != identity
            or data.get("detectors") != list(detectors)
            or data.get("coverage") != expected_coverage
        ):
            raise ValueError("MicroFreshener result identity or detector selection differs")
        result = data["results"]
        if (
            not isinstance(result, dict)
            or result.get("groups") != []
            or not isinstance(result.get("nodes"), list)
        ):
            raise ValueError("Malformed MicroFreshener results")
        findings = []
        wobbly_findings = []
        suggestions = []
        seen = set()
        for node in result["nodes"]:
            if node.get("type") == "software":
                if (
                    "wobbly" not in detectors
                    or node.get("name") not in owners
                    or node["name"] in seen
                ):
                    raise ValueError("Invalid wobbly service ownership")
                seen.add(node["name"])
                if not isinstance(node.get("smells"), list) or len(node["smells"]) != 1:
                    raise ValueError("Invalid wobbly smells")
                smell = node["smells"][0]
                if (
                    smell.get("name") != "Wobbly-service-interaction"
                    or smell.get("nodes") != []
                    or not isinstance(smell.get("links"), list)
                    or not smell["links"]
                ):
                    raise ValueError("Invalid wobbly detector evidence")
                linked = set()
                for link in smell["links"]:
                    identifier = link.get("evidence_id")
                    expected = input_links.get(identifier)
                    operation_fact = operation_facts.get(identifier)
                    if (
                        expected is None
                        or operation_fact is None
                        or identifier in linked
                        or link
                        != {k: expected[k] for k in ("source", "target", "type", "evidence_id")}
                        or link["source"] != node["name"]
                        or operation_fact.timeout is not False
                        or operation_fact.circuit_breaker is not False
                    ):
                        raise ValueError("Wobbly finding contains unsupported operation evidence")
                    linked.add(identifier)
                    wobbly_findings.append(
                        Violation(
                            severity=Severity.WARNING,
                            file=operation_fact.file,
                            line_number=operation_fact.line,
                            line_content="Direct client declaration",
                            rule_id=RuleId.MICROFRESHENER_WOBBLY,
                            issue=f"{operation_fact.source} declares an unprotected direct-client operation to {operation_fact.destination}: {operation_fact.operation}.",
                            presentation=FindingPresentation(
                                identity=(operation_fact.evidence_id,),
                                title="Unprotected direct-client operation",
                                category="resilience",
                                entities=(
                                    ReportEntity("Consumer", operation_fact.source),
                                    ReportEntity(
                                        "Producer", operation_fact.destination or "unknown"
                                    ),
                                    ReportEntity("Operation", operation_fact.operation),
                                    ReportEntity(
                                        "Scope",
                                        "Modeled direct client; caller wrappers and execution are unknown",
                                    ),
                                ),
                            ),
                        )
                    )
                if not isinstance(smell.get("refactorings"), list):
                    raise ValueError("Malformed wobbly refactoring suggestions")
                for suggestion in smell["refactorings"]:
                    if not isinstance(suggestion, dict) or not all(
                        isinstance(suggestion.get(k), str) and suggestion[k].strip()
                        for k in ("name", "description")
                    ):
                        raise ValueError("Malformed refactoring suggestion")
                    suggestions.append(
                        RefactoringSuggestion(
                            owners[node["name"]],
                            suggestion["name"],
                            suggestion["description"],
                            "wobbly",
                        )
                    )
                continue
            if DETECTOR not in detectors:
                raise ValueError("Unselected datastore detector result")
            database_id = node["name"]
            if (
                database_id not in identities
                or database_id in seen
                or node.get("type") != "datastore"
            ):
                raise ValueError("MicroFreshener finding has invalid datastore ownership")
            seen.add(database_id)
            if not isinstance(node.get("smells"), list) or len(node["smells"]) != 1:
                raise ValueError("Unexpected MicroFreshener smells")
            smell = node["smells"][0]
            if (
                smell.get("name") != "Shared-persistency"
                or smell.get("nodes") != []
                or not isinstance(smell.get("links"), list)
            ):
                raise ValueError("Unexpected MicroFreshener detector result")
            linked_services = set()
            for link in smell["links"]:
                pair = link["source"], link["target"]
                if (
                    link.get("evidence_id") not in input_links
                    or any(
                        link.get(k) != input_links[link["evidence_id"]][k]
                        for k in ("source", "target", "type")
                    )
                    or pair not in pairs
                    or pair[0] not in owners
                    or pair[1] != database_id
                    or link.get("type") != "interaction"
                ):
                    raise ValueError("MicroFreshener finding contains unsupported evidence")
                if pair[0] in linked_services:
                    raise ValueError("Duplicate MicroFreshener evidence")
                linked_services.add(pair[0])
            if len(linked_services) < 2:
                raise ValueError("Shared persistence finding requires distinct services")
            names = tuple(sorted(owners[s] for s in linked_services))
            database = identities[database_id]
            findings.append(
                Violation(
                    severity=Severity.WARNING,
                    file="Multiple Services",
                    line_number=0,
                    line_content=f"Shared by: {', '.join(names)}",
                    rule_id=RuleId.MICROFRESHENER_DATABASE,
                    issue=f"Shared database: '{database}' is referenced by {len(names)} services.",
                    presentation=FindingPresentation(
                        identity=(database, *names),
                        title="Shared database reference",
                        category="shared database",
                        entities=(
                            ReportEntity("Database", database),
                            ReportEntity("Services", ", ".join(names), names),
                            ReportEntity("Engine", "microFreshener Shared-persistency"),
                        ),
                        sources=tuple(
                            source
                            for r in databases.references
                            if r.identity == database and r.service in names
                            for source in r.sources
                        ),
                    ),
                )
            )
            if not isinstance(smell.get("refactorings"), list):
                raise ValueError("Malformed refactoring suggestions")
            for suggestion in smell["refactorings"]:
                if not isinstance(suggestion, dict) or not all(
                    isinstance(suggestion.get(k), str) and suggestion[k].strip()
                    for k in ("name", "description")
                ):
                    raise ValueError("Malformed refactoring suggestion")
                suggestions.append(
                    RefactoringSuggestion(database, suggestion["name"], suggestion["description"])
                )
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ScanError(f"Invalid microFreshener output: {exc}") from exc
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
    for _key, call in sorted(generic.items()):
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
