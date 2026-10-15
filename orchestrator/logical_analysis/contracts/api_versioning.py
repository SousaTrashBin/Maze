import re
from pathlib import Path

from orchestrator.core.analysis.base_validator import ValidationScope
from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.coverage import CoverageIssue, CoverageReason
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

    scope = ValidationScope.SERVICE

    @property
    def specificity_name(self) -> str:
        return "No API Versioning"

    @property
    def description(self) -> str:
        return "Checks REST endpoint paths and their service's default version prefix."

    @staticmethod
    def _versioned_services(target: Path, *, context: AnalysisContext | None = None) -> set[Path]:
        context = context if context is not None else AnalysisContext.for_target(target)
        services = [target / service.root for service in context.services()]
        versioned = set()
        for service in services:
            resources = service / "src/main/resources"
            config = context.config(resources) if resources.is_dir() else {}
            if any(VERSION_SEGMENT.search(config.get(key, "")) for key in VERSION_PATH_PROPERTIES):
                versioned.add(service)
        return versioned

    async def validate_context(self, context: AnalysisContext) -> ValidationResult:
        target = context.target
        versioned = self._versioned_services(target, context=context)
        services = context.services()
        facts = await context.rest()
        endpoints = await context.provider_inventory()
        coverage = [
            c
            for c in facts.coverage
            if "JavaParser" in c.detail or c.reason is CoverageReason.UNSUPPORTED_SOURCE
        ]
        coverage.extend(context.contract_coverage)
        violations = []
        for endpoint in endpoints:
            service_root = next(
                (target / s.root for s in services if s.name == endpoint.service), target
            )
            if endpoint.versioned or service_root in versioned:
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
            unversioned = [
                path
                for path in endpoint.paths
                if not VERSION_SEGMENT.search(path)
                and not any(segment in {"error", "actuator"} for segment in path.split("/"))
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
                                target, endpoint.file, endpoint.line, endpoint.service
                            ),
                            # These facts lack method/parameter columns; two
                            # same-line declarations can otherwise collide.
                            identity=None,
                            title="API routes without supported version routing",
                            category="version routing",
                            entities=(
                                ReportEntity("Service", endpoint.service),
                                ReportEntity("Routes", ", ".join(unversioned), tuple(unversioned)),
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
            failure_reason=context.provider_selection_failure,
            notes=(
                "Version checks support numeric URI segments, X-API-Version/API-Version/Version routing conditions, and versioned media types; custom strategies remain outside this bounded policy.",
            ),
        )
