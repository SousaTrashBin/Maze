"""Positive provider declarations compared with current owned API documentation."""

import re
from pathlib import Path
from typing import Any

from orchestrator.core.base_validator import BaseValidator, TargetPath
from orchestrator.core.cache import CURRENT_EXTRACTION
from orchestrator.core.checks import LogicalCheckId
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.java_facts import JavaEndpoint
from orchestrator.core.models import Severity, ValidationResult, Violation
from orchestrator.core.openapi import effective_operation_paths
from orchestrator.core.openapi import resolve_schema as _resolve
from orchestrator.core.openapi_generation import GenerationEngine, generation_coverage
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.rules import RuleId
from orchestrator.core.source import source_excerpt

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


def _inventory(spec: dict[str, Any]) -> tuple[dict[tuple[str, str], str], bool]:
    paths = spec.get("paths")
    if not isinstance(paths, dict):
        raise ValueError("Provider drift requires OpenAPI paths objects")
    result: dict[tuple[str, str], str] = {}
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
            result[key] = sorted(effective)[0]
    return result, unknown


class ProviderSpecDriftValidator(BaseValidator):
    check_id = LogicalCheckId.PROVIDER_SPEC_DRIFT
    name = "Provider specification drift"
    description = "Compare supported generated operations with current declared documentation."

    async def validate(self, target_dir: TargetPath) -> ValidationResult:
        target = Path(target_dir).resolve()
        cache = CURRENT_EXTRACTION.get()
        if cache is None or cache.target != target:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="Provider drift requires prepared declared/generated contract pairs.",
            )
        declared = {c.service: c for c in cache.declared_contracts}
        generated = {c.service: c for c in cache.generated_contracts}
        if len(declared) != len(cache.declared_contracts) or len(generated) != len(
            cache.generated_contracts
        ):
            raise ValueError("Duplicate provider drift contract ownership")
        pairs = sorted(declared.keys() & generated.keys())
        if not pairs:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="No owned declared/generated contract pair is available.",
            )
        findings = []
        coverage = list(cache.spec_coverage.get(target, ()))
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
            service_root = next((s.root for s in cache.java_services if s.name == service), None)
            selection = (
                cache.deployment_context.service_for(target / service_root)
                if cache.deployment_context and service_root is not None
                else None
            )
            if cache.deployment_context and selection is None:
                gap("Generation has no matching selected service deployment context.")
                continue
            if selection is not None and (
                selection.profile != current.profile or selection.framework != current.framework
            ):
                gap("Generation profile/framework does not match the selected deployment context.")
                continue
            expected, unknown_declared = _inventory(document.decode())
            observed, unknown_generated = _inventory(current.decode())
            if unknown_declared:
                gap(
                    "Declared operation templates, references or server bases are ambiguous/unsupported; absence cannot be established."
                )
                continue
            if unknown_generated:
                gap(
                    "Some generated operation templates, references or server bases are ambiguous/unsupported."
                )
            endpoints = cache.rest.endpoints if cache.rest else ()
            witnesses: dict[str, list[JavaEndpoint]] = {}
            for endpoint in endpoints:
                if (
                    endpoint.service != service
                    or endpoint.uncertain
                    or not any(Path(endpoint.file).is_relative_to(i.path) for i in current.inputs)
                ):
                    continue
                for path in endpoint.paths:
                    normalized = canonical_path(current.context_path.rstrip("/") + path)
                    if normalized is not None:
                        witnesses.setdefault(normalized, []).append(endpoint)
            for method, path in sorted(observed.keys() - expected.keys()):
                evidence = witnesses.get(path, [])
                if len(evidence) != 1:
                    gap(
                        f"{method} {observed[method, path]} lacks an unambiguous supported source declaration."
                    )
                    continue
                source = evidence[0]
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
            notes=(
                "Current generated → current declared operation inventory only; schemas, response behavior and runtime registration are not checked.",
            ),
        )
