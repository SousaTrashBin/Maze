import re
from dataclasses import replace

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.application import ApplicationModel
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.evidence import EvidenceOrigin
from orchestrator.core.java.models import JavaEndpoint
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.core.source import source_excerpt
from orchestrator.logical_analysis.contracts.base import ContractAnalysisValidator

VERSION_PATH_PROPERTIES = (
    "server.servlet.context-path",
    "spring.mvc.servlet.path",
    "spring.webflux.base-path",
    "quarkus.http.root-path",
    "quarkus.resteasy.path",
    "quarkus.resteasy-reactive.path",
)
VERSION_SEGMENT = re.compile(r"/v[0-9]+(?:/|$)")


class ApiVersioningValidator(ContractAnalysisValidator):
    check_id = LogicalCheckId.API_VERSIONING

    @property
    def specificity_name(self) -> str:
        return "No API Versioning"

    @property
    def description(self) -> str:
        return "Checks REST endpoint paths and their service's default version prefix."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        versioned = set()
        unresolved = {}
        for service in model.services:
            values = model.configuration.get(service.root, {})
            prefixes = {key: values[key] for key in VERSION_PATH_PROPERTIES if key in values}
            if any(VERSION_SEGMENT.search(value) for value in prefixes.values()):
                versioned.add(service.name)
            elif unknown := sorted(k for k, v in prefixes.items() if "${" in v or "#{" in v):
                unresolved[service.name] = (service.root, unknown)
        facts = model.rest
        endpoints = model.provider_endpoints
        coverage = [
            c
            for c in facts.coverage
            if "JavaParser" in c.detail or c.reason is CoverageReason.UNSUPPORTED_SOURCE
        ]
        coverage.extend(model.contract_coverage)
        # An unknown service path prefix may carry the version, so its routes abstain.
        coverage.extend(
            CoverageIssue(
                CoverageReason.UNKNOWN_SCHEMA,
                root,
                0,
                f"{name}: path prefix {', '.join(keys)} is unresolved; route versioning is unknown.",
            )
            for name, (root, keys) in sorted(unresolved.items())
            if any(e.service == name for e in endpoints)
        )
        violations = []
        # A mapping without a method is one declaration, not one finding per HTTP method.
        merged: dict[tuple[str, str, int, tuple[str, ...]], JavaEndpoint] = {}
        for endpoint in endpoints:
            key = (endpoint.service, endpoint.file, endpoint.line, endpoint.paths)
            if (previous := merged.get(key)) is None:
                merged[key] = endpoint
            elif previous.methods is not None and endpoint.methods is not None:
                merged[key] = replace(
                    previous, methods=tuple(dict.fromkeys((*previous.methods, *endpoint.methods)))
                )
            else:
                merged[key] = replace(previous, methods=None)
        for endpoint in merged.values():
            if endpoint.versioned or endpoint.service in versioned | unresolved.keys():
                continue
            if (
                endpoint.uncertain
                or not endpoint.paths
                or any("${" in path or "#{" in path for path in endpoint.paths)
            ):
                coverage.append(
                    CoverageIssue(
                        CoverageReason.UNKNOWN_SCHEMA,
                        endpoint.file,
                        endpoint.line,
                        "Effective endpoint path or version routing condition is unresolved.",
                    )
                )
                continue
            html_only = bool(endpoint.declared_media) and all(
                media.split(";", 1)[0].strip().lower() == "text/html"
                for media in endpoint.declared_media or ()
            )
            if (
                html_only
                and endpoint.origin is EvidenceOrigin.DIRECT_SOURCE
                and not endpoint.conditions
                and endpoint.methods
                and set(endpoint.methods) <= {"GET", "HEAD"}
            ):
                continue
            unversioned = [
                path
                for path in endpoint.paths
                if not VERSION_SEGMENT.search(path)
                and not any(segment in {"error", "actuator"} for segment in path.split("/"))
                # Gateway circuit-breaker fallbacks answer for unavailable services, not as an API.
                and "fallback" not in path.rsplit("/", 1)[-1].lower()
            ]
            if unversioned:
                violations.append(
                    Violation(
                        rule_id=RuleId.API_VERSIONING,
                        severity=Severity.WARNING,
                        file=endpoint.file,
                        line_number=endpoint.line,
                        line_content="",
                        presentation=FindingPresentation(
                            sources=source_excerpt(
                                model.source_files, endpoint.file, endpoint.line, endpoint.service
                            ),
                            # These facts lack method/parameter columns; two
                            # same-line declarations can otherwise collide.
                            identity=None,
                            title="API routes without supported version routing",
                            category="version routing",
                            entities=(
                                ReportEntity("Service", endpoint.service),
                                ReportEntity("Routes", ", ".join(unversioned), tuple(unversioned)),
                                ReportEntity(
                                    "Methods", ", ".join(endpoint.methods or ()) or "Unknown"
                                ),
                                ReportEntity(
                                    "Declared response media",
                                    ", ".join(endpoint.declared_media or ()) or "Unknown",
                                ),
                                ReportEntity(
                                    "Applicability",
                                    "Explicit HTML/UI response; review whether API version routing applies."
                                    if html_only
                                    else "API version routing policy; response purpose is not established.",
                                ),
                                ReportEntity("Declaration", f"{endpoint.file}:{endpoint.line}"),
                            ),
                        ),
                        issue="No supported URI, header or media-type version routing condition is declared for "
                        + ", ".join(unversioned)
                        + ".",
                    )
                )
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            capabilities=tuple(c for c in facts.capabilities if c.check_id == self.check_id),
            violations=tuple(violations),
            coverage=tuple(coverage),
            failure_reason=model.provider_failure,
            notes=(
                "Version checks support numeric URI segments, X-API-Version/API-Version/Version routing conditions, and versioned media types; custom strategies remain outside this bounded policy.",
            ),
        )
