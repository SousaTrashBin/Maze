"""Compare bounded static consumer operations against existing producer contracts."""

import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from orchestrator.core.base_validator import BaseValidator, TargetPath
from orchestrator.core.checks import LogicalCheckId
from orchestrator.core.contracts import OpenApiSpecRepository
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.models import Severity, ValidationResult, Violation
from orchestrator.core.presentation import (
    FindingPresentation,
    ReportEntity,
    ReportFragment,
    ResponseComparison,
    SourceExcerpt,
)
from orchestrator.core.rest import RestOperation, rest_facts
from orchestrator.core.rules import RuleId
from orchestrator.core.source import source_excerpt

_SCALARS = {
    "String": "string",
    "Integer": "integer",
    "Long": "integer",
    "int": "integer",
    "long": "integer",
    "Boolean": "boolean",
    "boolean": "boolean",
    "Double": "number",
    "Float": "number",
    "double": "number",
    "float": "number",
}


def _resolve(value: Any, spec: dict[str, Any]) -> dict[str, Any] | None:
    visited: set[str] = set()
    while isinstance(value, dict) and "$ref" in value:
        reference = value["$ref"]
        if not isinstance(reference, str) or not reference.startswith("#/") or reference in visited:
            return None
        visited.add(reference)
        value = spec
        for part in reference[2:].split("/"):
            value = (
                value.get(part.replace("~1", "/").replace("~0", "~"))
                if isinstance(value, dict)
                else None
            )
    return value if isinstance(value, dict) else None


@dataclass(frozen=True, slots=True)
class _Route:
    path: str
    item: dict[str, Any]
    operation: dict[str, Any] | None


def effective_operation_paths(
    spec: dict[str, Any], name: str, item: dict[str, Any], operation: dict[str, Any] | None
) -> tuple[set[str], bool]:
    """Resolve literal server bases without interpreting deployment transformations."""
    unresolved = False
    servers = (operation or {}).get("servers", item.get("servers", spec.get("servers")))
    if servers is None or servers == []:
        servers = [{"url": "/"}]
    if not isinstance(servers, list):
        return set(), True
    effective_paths: set[str] = set()
    for server in servers:
        url = server.get("url") if isinstance(server, dict) else None
        if not isinstance(url, str) or "{" in url or "}" in url:
            unresolved = True
            continue
        try:
            parsed = urlsplit(url)
        except ValueError:
            unresolved = True
            continue
        if parsed.query or parsed.fragment:
            unresolved = True
            continue
        effective = parsed.path.rstrip("/") + name
        effective_paths.add(effective)
    return effective_paths, unresolved


def _routes(spec: dict[str, Any], call: RestOperation) -> tuple[tuple[_Route, ...], bool]:
    """Match effective operation URLs; unresolved bases cannot prove absence."""
    matches: list[_Route] = []
    unresolved = False
    for name, value in spec["paths"].items():
        item = _resolve(value, spec)
        if item is None:
            unresolved = True
            continue
        operation = _resolve(item.get(call.method.lower()), spec)
        if call.method.lower() in item and operation is None:
            unresolved = True
            continue
        paths, unknown = effective_operation_paths(spec, name, item, operation)
        unresolved |= unknown
        effective_paths = {
            path
            for path in paths
            if re.fullmatch(re.sub(r"\\\{[^}]+\\\}", "[^/]+", re.escape(path)), call.path or "")
        }
        if effective_paths:
            matches.extend(_Route(path, item, operation) for path in sorted(effective_paths))
    exact = [match for match in matches if match.path == call.path]
    return tuple(exact or matches), unresolved


class RestCompatibilityValidator(BaseValidator):
    check_id = LogicalCheckId.REST_COMPATIBILITY

    name = "REST consumer compatibility"
    description = "Compare bounded static consumer REST operations to producer OpenAPI contracts."

    async def validate(self, target_dir: TargetPath) -> ValidationResult:
        target = Path(target_dir).resolve()
        repository = OpenApiSpecRepository()
        specs = repository.load(target)
        findings: list[Violation] = []
        extracted = await rest_facts(target)
        coverage: list[CoverageIssue] = [*extracted.coverage, *repository.coverage]
        for call in extracted.operations:
            public_request = call
            if call.contract_owner is not None:
                call = replace(call, destination=call.contract_owner, path=call.contract_path)

            def gap(reason: CoverageReason, detail: str, call: RestOperation = call) -> None:
                coverage.append(CoverageIssue(reason, call.file, call.line, detail))

            def error(
                detail: str,
                call: RestOperation = call,
                public_request: RestOperation = public_request,
                rule_id: str | None = None,
                category: str = "response shape",
                message: tuple[ReportFragment, ...] = (),
                sources: tuple[SourceExcerpt, ...] = (),
                response: ResponseComparison | None = None,
            ) -> None:
                findings.append(
                    Violation(
                        severity=Severity.ERROR,
                        file=str(target / call.file),
                        line_number=call.line,
                        line_content="",
                        issue=detail,
                        details=(
                            f"Consumer: {call.source}",
                            f"Producer: {call.destination}",
                            f"Request: {call.method} {call.path}",
                        ),
                        rule_id=rule_id
                        or {
                            "missing route": RuleId.REST_ROUTE,
                            "missing operation": RuleId.REST_METHOD,
                            "response shape": RuleId.REST_RESPONSE,
                            "required query parameter": RuleId.REST_QUERY,
                            "required header parameter": RuleId.REST_HEADER,
                        }[category],
                        presentation=FindingPresentation(
                            identity=(
                                call.source,
                                call.destination or "",
                                call.method,
                                call.path or "",
                                "consumer → producer",
                                category,
                            ),
                            title="REST consumer/producer disagreement",
                            category=category,
                            sources=(
                                *(
                                    call.routing_sources
                                    if category in {"missing route", "missing operation"}
                                    and call.routing_sources
                                    else source_excerpt(target, call.file, call.line, call.source)
                                ),
                                *sources,
                            ),
                            message=message,
                            response=response,
                            entities=(
                                ReportEntity("Consumer", call.source),
                                ReportEntity("Producer", call.destination or "unresolved"),
                                ReportEntity("Request", f"{call.method} {call.path}"),
                                ReportEntity(
                                    "Producer contracts",
                                    ", ".join(repository.paths.get(call.destination or "", ()))
                                    or "path unavailable",
                                ),
                                ReportEntity(
                                    "Comparison",
                                    "consumer → producer"
                                    if category != "response shape"
                                    else "producer → consumer response",
                                ),
                                *(
                                    (
                                        ReportEntity(
                                            "Public request",
                                            f"{public_request.method} {public_request.path}",
                                        ),
                                        ReportEntity(
                                            "Contract binding", public_request.contract_detail or ""
                                        ),
                                        ReportEntity(
                                            "Deployed destination",
                                            public_request.destination
                                            or "no local service binding",
                                        ),
                                    )
                                    if public_request.contract_detail is not None
                                    else ()
                                ),
                            ),
                        ),
                    )
                )

            if public_request.contract_detail is not None and (
                public_request.contract_owner is None or public_request.contract_path is None
            ):
                gap(
                    public_request.contract_coverage_reason or CoverageReason.MISSING_CONTRACT,
                    public_request.contract_detail,
                )
                continue
            if call.destination is None or call.path is None:
                gap(
                    CoverageReason.DYNAMIC_DESTINATION,
                    "REST destination or path could not be resolved statically.",
                )
                continue
            spec = specs.get(call.destination)
            if spec is None:
                gap(
                    CoverageReason.MISSING_CONTRACT,
                    f"No producer OpenAPI contract for {call.destination}.",
                )
                continue
            matches, unresolved = _routes(spec, call)
            if unresolved:
                gap(
                    CoverageReason.UNKNOWN_SCHEMA,
                    "Producer path, operation or server base URL cannot be resolved; server variables are not inferred.",
                )
            if not matches:
                if not unresolved:
                    error(
                        f"{call.destination} does not declare REST path {call.path}.",
                        category="missing route",
                    )
                continue
            if len(matches) != 1:
                gap(
                    CoverageReason.AMBIGUOUS_SERVICE,
                    "Multiple producer paths match the consumer path.",
                )
                continue
            path_item = matches[0].item
            operation = matches[0].operation
            if operation is None:
                if not unresolved:
                    error(
                        f"{call.destination} does not declare {call.method} {call.path}.",
                        category="missing operation",
                    )
                continue
            parameters: dict[tuple[str, str], dict[str, Any]] = {}
            for parameter in [*path_item.get("parameters", []), *operation.get("parameters", [])]:
                resolved = _resolve(parameter, spec)
                if resolved is None:
                    gap(CoverageReason.UNKNOWN_SCHEMA, "Producer parameter cannot be resolved.")
                    continue
                parameters[(str(resolved.get("in")), str(resolved.get("name")))] = resolved
            for (location, name), parameter in parameters.items():
                if not parameter.get("required") or location not in {"query", "header"}:
                    continue
                known = call.query_known if location == "query" else call.headers_known
                supplied = call.query_parameters if location == "query" else call.header_parameters
                if name in supplied:
                    continue
                if known:
                    error(
                        f"{call.destination} requires {location} parameter {name} for {call.method} {call.path}.",
                        category=f"required {location} parameter",
                    )
                else:
                    gap(
                        CoverageReason.UNKNOWN_SCHEMA,
                        f"Cannot establish whether required {location} parameter {name} is supplied.",
                    )
            from orchestrator.logical_analysis.contract_analysis.request_compatibility import (
                compare_request,
            )

            request_issues, request_gaps = compare_request(call, extracted.dtos, operation, spec)
            for request_issue in request_issues:
                error(
                    request_issue.message,
                    rule_id=RuleId.REST_REQUEST,
                    category="request shape",
                    message=request_issue.fragments,
                    sources=source_excerpt(
                        target, request_issue.file, request_issue.line, call.source
                    )
                    if request_issue.file and request_issue.line > 0
                    else (),
                )
            for detail in request_gaps:
                gap(CoverageReason.UNKNOWN_SCHEMA, detail)
            if call.call_name in {"put", "delete", "headForHeaders", "optionsForAllow"}:
                # These APIs do not deserialize the response body into a DTO/scalar.
                continue
            expected = _SCALARS.get((call.response_type or "").removeprefix("java.lang."))
            if call.response_type in {"String", "java.lang.String"}:
                # Spring StringHttpMessageConverter can return raw JSON text.
                expected = None
            responses = operation.get("responses", {})
            successful = [
                (str(code), _resolve(value, spec))
                for code, value in responses.items()
                if str(code).startswith("2")
            ]
            compatible_types = {expected, "integer"} if expected == "number" else {expected}
            if not successful:
                gap(CoverageReason.UNKNOWN_SCHEMA, "Producer success responses are missing.")
            for code, response in successful:
                content = response.get("content") if response is not None else None
                if not isinstance(content, dict) or not content:
                    gap(
                        CoverageReason.UNKNOWN_SCHEMA,
                        f"Success response {code} content is unresolved or absent.",
                    )
                    continue
                incompatible: list[tuple[str, ResponseComparison | None]] = []
                incompatible_media = 0
                for media_name, media in content.items():
                    label = f"Success response {code} ({media_name})"
                    schema = (
                        _resolve(media.get("schema"), spec) if isinstance(media, dict) else None
                    )
                    if schema is None:
                        gap(CoverageReason.UNKNOWN_SCHEMA, f"{label} schema is unresolved.")
                        continue
                    issues: tuple[str, ...] = ()
                    comparison = None
                    if expected:
                        kind = schema.get("type")
                        if not isinstance(kind, str) or any(
                            key in schema for key in ("allOf", "anyOf", "oneOf", "not")
                        ):
                            gap(
                                CoverageReason.UNKNOWN_SCHEMA,
                                f"{label} scalar shape is unresolved.",
                            )
                        elif kind not in compatible_types:
                            issues = (
                                f"{call.destination} {label.lower()} schema is incompatible with consumer {call.response_type}.",
                            )
                            comparison = ResponseComparison(
                                status=code,
                                media=str(media_name),
                                producer=call.destination,
                                producer_type=kind,
                                consumer=call.source,
                                consumer_type=call.response_type or "",
                            )
                        if schema.get("nullable"):
                            gap(
                                CoverageReason.UNKNOWN_SCHEMA,
                                f"{label} null handling is not established.",
                            )
                    elif extracted.dtos and call.response_type not in {
                        "String",
                        "java.lang.String",
                    }:
                        from orchestrator.logical_analysis.contract_analysis.dto_compatibility import (
                            dto_response,
                        )

                        issues, gaps = dto_response(call, extracted.dtos, (schema,), spec)
                        for detail in gaps:
                            gap(CoverageReason.UNKNOWN_SCHEMA, f"{label}: {detail}")
                    else:
                        gap(
                            CoverageReason.UNKNOWN_SCHEMA,
                            f"{label} consumer response shape is not established.",
                        )
                    if issues:
                        incompatible_media += 1
                        incompatible.extend((issue, comparison) for issue in issues)
                # No Accept/header selection is inferred. Alternative media can make
                # an otherwise incompatible representation inapplicable to this call.
                if incompatible_media == len(content):
                    for issue, comparison in incompatible:
                        error(issue, response=comparison)
                elif incompatible:
                    gap(
                        CoverageReason.UNKNOWN_SCHEMA,
                        f"Success response {code} media selection is unknown: "
                        + " ".join(issue for issue, _ in incompatible),
                    )
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=tuple(findings),
            coverage=tuple(coverage),
            capabilities=tuple(c for c in extracted.capabilities if c.check_id == self.check_id),
        )
