"""Positive provider declarations compared with current owned API documentation."""

import re
from pathlib import Path
from typing import Any

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.analysis.context_validator import ContextValidator
from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.contracts.generation import GenerationEngine, generation_coverage
from orchestrator.core.contracts.openapi_schema import effective_operation_paths
from orchestrator.core.contracts.openapi_schema import resolve_schema as _resolve
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.integrations.autooas import AutoOasOperation
from orchestrator.core.java.models import JavaEndpoint
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.core.source import source_excerpt
from orchestrator.logical_analysis.contracts.provider_response_drift import compare_scalar_response

_METHODS = frozenset({"get", "post", "put", "delete", "patch", "head", "options", "trace"})
_PARAMETER = re.compile(r"\{[A-Za-z_][A-Za-z0-9_]*\}")


def canonical_path(path: str) -> str | None:
    """Parameter names may differ; prefixes, literals and final slashes may not."""
    normalized = _PARAMETER.sub("{}", path)
    if (
        not path.startswith("/")
        or any(c in normalized.replace("{}", "") for c in "{}*?#%\\")
        or any(p in {".", ".."} for p in path.split("/"))
        or "//" in path
    ):
        return None
    return normalized


def _operation_inventory(
    spec: dict[str, Any],
) -> tuple[dict[tuple[str, str], tuple[str, dict[str, Any]]], bool]:
    paths = spec.get("paths")
    if not isinstance(paths, dict):
        raise ValueError("Provider drift requires OpenAPI paths objects")
    result: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {}
    unknown = False
    for name, value in paths.items():
        if not isinstance(name, str) or not name.startswith("/"):
            raise ValueError("Invalid OpenAPI path in provider drift input")
        item = _resolve(value, spec)
        if item is None:
            unknown = True
            continue
        for method in sorted(_METHODS & item.keys()):
            operation = _resolve(item[method], spec)
            if operation is None:
                unknown = True
                continue
            effective, unresolved = effective_operation_paths(spec, name, item, operation)
            normalized = {canonical_path(p) for p in effective}
            if unresolved or len(normalized) != 1 or None in normalized:
                unknown = True
                continue
            path = next(iter(normalized))
            assert path is not None
            key = (method.upper(), path)
            if key in result:
                unknown = True
            result[key] = (sorted(effective)[0], operation)
    return result, unknown


def _inventory(spec: dict[str, Any]) -> tuple[dict[tuple[str, str], str], bool]:
    operations, unknown = _operation_inventory(spec)
    return {key: value[0] for key, value in operations.items()}, unknown


class ProviderSpecDriftValidator(ContextValidator):
    check_id = LogicalCheckId.PROVIDER_SPEC_DRIFT
    name = "Provider specification drift"
    description = "Compare supported generated operations with current declared documentation."

    async def validate_context(self, context: AnalysisContext) -> ValidationResult:
        target = context.target
        if not context.has_extraction_context:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="Provider drift requires prepared declared/generated contract pairs.",
            )
        await context.ensure_providers()
        declared = {c.service: c for c in context.declared_contracts}
        generated = {c.service: c for c in context.generated_contracts}
        if len(declared) != len(context.declared_contracts) or len(generated) != len(
            context.generated_contracts
        ):
            raise ValueError("Duplicate provider drift contract ownership")
        pairs = sorted(declared.keys() & generated.keys())
        if not pairs:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="No owned declared/generated contract pair is available."
                if context.provider_selection_failure is None
                else None,
                failure_reason=context.provider_selection_failure,
                coverage=context.contract_coverage,
            )
        findings = []
        coverage = list(context.contract_coverage)
        for service in pairs:
            current, document = generated[service], declared[service]
            location = document.paths[0] if document.paths else current.manifest.path

            def gap(detail: str, location: str = location, service: str = service) -> None:
                coverage.append(
                    CoverageIssue(CoverageReason.UNSUPPORTED, location, 0, f"{service}: {detail}")
                )

            limits = generation_coverage(current)
            if limits not in coverage:
                coverage.append(limits)
            if current.engine is not GenerationEngine.AUTOOAS:
                gap(
                    "Compiled-input/source correspondence is not established; operation drift abstains."
                )
                continue
            service_root = next((s.root for s in context.java_services if s.name == service), None)
            selection = (
                context.deployment.service_for(target / service_root)
                if context.deployment and service_root is not None
                else None
            )
            if context.deployment and selection is None:
                gap("Generation has no matching selected service deployment context.")
                continue
            if selection is not None and (
                selection.profile != current.profile or selection.framework != current.framework
            ):
                gap("Generation profile/framework does not match the selected deployment context.")
                continue
            declared_document, generated_document = document.decode(), current.decode()
            declared_operations, unknown_declared = _operation_inventory(declared_document)
            generated_operations, unknown_generated = _operation_inventory(generated_document)
            expected = {key: value[0] for key, value in declared_operations.items()}
            observed = {key: value[0] for key, value in generated_operations.items()}
            if unknown_declared:
                gap(
                    "Declared operation templates, references or server bases are ambiguous/unsupported; absence cannot be established."
                )
                continue
            if unknown_generated:
                gap(
                    "Some generated operation templates, references or server bases are ambiguous/unsupported."
                )
            endpoints = context.provider_endpoints
            generated_witnesses: dict[tuple[str, str], list[AutoOasOperation]] = {}
            for operation in current.operations:
                item = generated_document["paths"][operation.path]
                paths, unknown = effective_operation_paths(
                    generated_document, operation.path, item, item[operation.method.lower()]
                )
                if unknown:
                    continue
                for route in paths:
                    normalized = canonical_path(route)
                    if normalized is not None:
                        generated_witnesses.setdefault((operation.method, normalized), []).append(
                            operation
                        )
            witnesses: dict[tuple[str, str], list[JavaEndpoint]] = {}
            for endpoint in endpoints:
                if (
                    endpoint.service != service
                    or endpoint.methods is None
                    or not any(Path(endpoint.file).is_relative_to(i.path) for i in current.inputs)
                ):
                    continue
                for path in dict.fromkeys(endpoint.paths):
                    normalized = canonical_path(current.context_path.rstrip("/") + path)
                    if normalized is not None:
                        for source_method in endpoint.methods:
                            witnesses.setdefault((source_method, normalized), []).append(endpoint)
            for method, path in sorted(generated_operations.keys() & declared_operations.keys()):
                # Generation's retained blanket coverage already records incomplete response
                # behavior. Without an explicit 200 there is no scalar candidate to compare.
                responses = generated_operations[method, path][1].get("responses")
                if not isinstance(responses, dict) or "200" not in responses:
                    continue
                evidence = witnesses.get((method, path), [])
                if len(evidence) != 1:
                    gap(
                        f"{method} {path} lacks a unique qualified method-specific source response witness."
                    )
                    continue
                endpoint = evidence[0]
                differences, response_limits = compare_scalar_response(
                    endpoint,
                    generated_operations[method, path][1],
                    declared_operations[method, path][1],
                    generated_document,
                    declared_document,
                )
                for limit in response_limits:
                    gap(f"{method} {path}: {limit}")
                for difference in differences:
                    findings.append(
                        Violation(
                            severity=Severity.WARNING,
                            file=endpoint.file,
                            line_number=endpoint.line,
                            line_content="",
                            rule_id=RuleId.PROVIDER_RESPONSE,
                            issue=(
                                f"{service} {method} {path} declares a {difference.source_type} JSON response "
                                f"but its OpenAPI 200 schema documents {difference.declared_type}."
                            ),
                            details=(
                                f"Schema path: {difference.schema_path}",
                                f"Declared contracts: {', '.join(document.paths)}",
                                f"Generator: {current.generator}; profile: {current.profile}",
                                "Bounded declaration/documentation discrepancy; runtime status, converter output and invocation are not established.",
                            ),
                            presentation=FindingPresentation(
                                identity=(
                                    service,
                                    method,
                                    path,
                                    difference.status,
                                    difference.media,
                                ),
                                title="Provider response declaration differs from documentation",
                                category="scalar response declaration drift",
                                sources=source_excerpt(
                                    target, endpoint.file, endpoint.line, service
                                ),
                                entities=(
                                    ReportEntity("Service", service),
                                    ReportEntity("Operation", f"{method} {path}"),
                                    ReportEntity(
                                        "Status/media", f"{difference.status} {difference.media}"
                                    ),
                                    ReportEntity("Schema path", difference.schema_path),
                                ),
                            ),
                        )
                    )
            for method, path in sorted(observed.keys() - expected.keys()):
                inventory_evidence: list[JavaEndpoint] | list[AutoOasOperation] = (
                    generated_witnesses.get((method, path), [])
                    if context.cache.extraction_mode is ExtractionMode.RESEARCH
                    else witnesses.get((method, path), [])
                )
                if len(inventory_evidence) != 1:
                    gap(
                        f"{method} {observed[method, path]} lacks an unambiguous supported source declaration."
                    )
                    continue
                source = inventory_evidence[0]
                findings.append(
                    Violation(
                        severity=Severity.WARNING,
                        file=source.file,
                        line_number=source.line,
                        line_content="",
                        rule_id=RuleId.PROVIDER_DRIFT,
                        issue=f"{service} generates {method} {observed[method, path]}, which its declared OpenAPI contract does not document.",
                        details=(
                            f"Declared contracts: {', '.join(document.paths) or 'path unavailable'}",
                            f"Generator: {current.generator}; manifest: {current.manifest.path}",
                            f"Selected profile: {current.profile}; context path: {current.context_path}",
                            "Bounded static declaration disagreement; deployment and invocation are not established.",
                        ),
                        presentation=FindingPresentation(
                            sources=source_excerpt(target, source.file, source.line, service),
                            identity=(service, method, path),
                            title="Provider operation missing from declared specification",
                            category="operation inventory drift",
                            entities=(
                                ReportEntity("Service", service),
                                ReportEntity(
                                    "Generated operation", f"{method} {observed[method, path]}"
                                ),
                                ReportEntity(
                                    "Declared contracts",
                                    ", ".join(document.paths) or "path unavailable",
                                ),
                            ),
                        ),
                    )
                )
            for method, path in sorted(expected.keys() - observed.keys()):
                gap(
                    f"Declared {method} {expected[method, path]} is absent from bounded generation; endpoint absence is not established."
                )
        for service in sorted(declared.keys() ^ generated.keys()):
            if service.startswith("external:"):
                continue
            coverage.append(
                CoverageIssue(
                    CoverageReason.MISSING_CONTRACT,
                    service,
                    0,
                    f"{service}: no declared/generated pair for operation drift.",
                )
            )
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=tuple(findings),
            coverage=tuple(coverage),
            failure_reason=context.provider_selection_failure,
            notes=(
                "Current generated → current declared operation inventory and qualified scalar 200 JSON response declarations only; complete schemas, actual serialization and runtime registration are not checked.",
            ),
        )
