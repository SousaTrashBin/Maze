"""Compare bounded static consumer operations against existing producer contracts."""

import re
from dataclasses import dataclass, replace
from typing import Any

from orchestrator.core.analysis.base_validator import BaseValidator
from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.analysis.contracts import ContractFacts, contract_facts
from orchestrator.core.application import ApplicationModel
from orchestrator.core.communication.http import RestOperation
from orchestrator.core.contracts.generation import ContractSource
from orchestrator.core.contracts.openapi_schema import effective_operation_paths
from orchestrator.core.contracts.openapi_schema import resolve_schema as _resolve
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.presentation import (
    FindingPresentation,
    ReportEntity,
    ReportFragment,
    ResponseComparison,
    SourceExcerpt,
)
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.core.source import source_excerpt
from orchestrator.logical_analysis.contracts.dto_compatibility import compare_response
from orchestrator.logical_analysis.contracts.request_compatibility import compare_request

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


@dataclass(frozen=True, slots=True)
class _Route:
    path: str
    item: dict[str, Any]
    operation: dict[str, Any] | None


_SEGMENT_TEMPLATE = re.compile(r"\{[\w.-]+\}")


def _overlaps_symbolic(left: str, right: str) -> bool:
    left_parts, right_parts = left.split("/"), right.split("/")
    return len(left_parts) == len(right_parts) and all(
        a == b
        or bool(a and b and (_SEGMENT_TEMPLATE.fullmatch(a) or _SEGMENT_TEMPLATE.fullmatch(b)))
        for a, b in zip(left_parts, right_parts, strict=True)
    )


def _route_family(path: str) -> tuple[str, ...]:
    return tuple("{}" if _SEGMENT_TEMPLATE.fullmatch(part) else part for part in path.split("/"))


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
            if (
                _overlaps_symbolic(path, call.path or "")
                if call.method_only and call.path_uncertain
                else re.fullmatch(
                    re.sub(r"\\\{[^}]+\\\}", "[^/]+", re.escape(path)), call.path or ""
                )
            )
        }
        if effective_paths:
            matches.extend(_Route(path, item, operation) for path in sorted(effective_paths))
    if call.method_only:
        return tuple(matches), unresolved
    exact = [match for match in matches if match.path == call.path]
    return tuple(exact or matches), unresolved


def _finding(
    model: ApplicationModel,
    repository: ContractFacts,
    selected_sources: dict[str, str],
    detail: str,
    call: RestOperation,
    public_request: RestOperation,
    rule_id: str | None,
    category: str,
    message: tuple[ReportFragment, ...],
    sources: tuple[SourceExcerpt, ...],
    response: ResponseComparison | None,
    severity: Severity,
) -> Violation:
    return Violation(
        severity=severity,
        file=call.file,
        line_number=call.line,
        line_content="",
        issue=detail,
        details=(
            f"Consumer: {call.source}",
            f"Producer: {call.destination}",
            f"Request: {call.method} {call.path}",
            f"Provider evidence: {selected_sources.get(call.destination or '', 'unavailable')}",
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
                    if category in {"missing route", "missing operation"} and call.routing_sources
                    else source_excerpt(model.source_files, call.file, call.line, call.source)
                ),
                *sources,
            ),
            message=message,
            response=response,
            entities=(
                ReportEntity("Consumer", call.source),
                ReportEntity("Producer", call.destination or "unresolved"),
                ReportEntity("Request", f"{call.method} {call.path}"),
                *(
                    (
                        ReportEntity("Call site", f"{call.file}:{call.line}:{call.column}"),
                        ReportEntity("Evidence", "conditional destination/path candidate"),
                    )
                    if call.path_uncertain
                    else ()
                ),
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
                        ReportEntity("Contract binding", public_request.contract_detail or ""),
                        ReportEntity(
                            "Deployed destination",
                            public_request.destination or "no local service binding",
                        ),
                    )
                    if public_request.contract_detail is not None
                    else ()
                ),
            ),
        ),
    )


class RestCompatibilityValidator(BaseValidator):
    check_id = LogicalCheckId.REST_COMPATIBILITY

    name = "REST consumer compatibility"
    description = "Compare bounded static consumer REST operations to producer OpenAPI contracts."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        repository = contract_facts(model)
        specs = repository.specs
        selected_sources = {
            s.service: s.engine.value if s.engine else s.source.value for s in repository.selections
        }
        policy_sources = {
            s.service: s.source is ContractSource.DECLARED for s in repository.selections
        }
        findings: list[Violation] = []
        extracted = model.rest
        coverage: list[CoverageIssue] = [*extracted.coverage, *repository.coverage]
        operations = list(extracted.operations)
        for trace in model.routing:
            sources = tuple(source for hop in trace.hops for source in hop.sources)
            if (
                trace.limits
                or trace.provider is None
                or trace.listener_port is None
                or trace.target_port is None
                or any(not hop.sources for hop in trace.hops)
            ):
                coverage.append(
                    CoverageIssue(
                        CoverageReason.UNSUPPORTED,
                        trace.file,
                        trace.line,
                        "Routing trace unresolved: "
                        + ", ".join(trace.limits or ("incomplete hop/listener evidence",)),
                    )
                )
                continue
            if trace.target_port != trace.listener_port:
                findings.append(
                    Violation(
                        severity=Severity.ERROR,
                        file=trace.file,
                        line_number=trace.line,
                        line_content="",
                        issue=f"Selected route targets port {trace.target_port}, but owned provider {trace.provider} is configured to listen on {trace.listener_port}.",
                        rule_id=RuleId.REST_PORT,
                        presentation=FindingPresentation(
                            identity=(trace.file, str(trace.line), trace.provider, "listener port"),
                            title="Deployment/provider listener disagreement",
                            category="listener port",
                            entities=(
                                ReportEntity("Producer", trace.provider),
                                ReportEntity("Target port", str(trace.target_port)),
                                ReportEntity("Listener port", str(trace.listener_port)),
                            ),
                            sources=sources,
                        ),
                    )
                )
                continue
            if trace.method is None:
                coverage.append(
                    CoverageIssue(
                        CoverageReason.UNSUPPORTED,
                        trace.file,
                        trace.line,
                        "Routing preserves an unknown incoming HTTP method; method and payload compatibility are unresolved.",
                    )
                )
            operations.append(
                RestOperation(
                    "routing:" + trace.file,
                    trace.provider,
                    trace.file,
                    trace.line,
                    trace.method or "*",
                    trace.path,
                    routing_sources=sources,
                    path_uncertain=trace.path_partial,
                )
            )
        for call in operations:
            public_request = call
            if call.contract_owner is not None:
                call = replace(call, destination=call.contract_owner, path=call.contract_path)

            def gap(reason: CoverageReason, detail: str, call: RestOperation = call) -> None:
                coverage.append(
                    CoverageIssue(
                        reason,
                        call.file,
                        call.line,
                        detail,
                        column=call.column if call.method_only and call.call_name else 0,
                        call_name=call.call_name if call.method_only else None,
                    )
                )

            def error(
                detail: str,
                call: RestOperation = call,
                public_request: RestOperation = public_request,
                rule_id: str | None = None,
                category: str = "response shape",
                message: tuple[ReportFragment, ...] = (),
                sources: tuple[SourceExcerpt, ...] = (),
                response: ResponseComparison | None = None,
                severity: Severity = Severity.ERROR,
            ) -> None:
                findings.append(
                    _finding(
                        model,
                        repository,
                        selected_sources,
                        detail,
                        call,
                        public_request,
                        rule_id,
                        category,
                        message,
                        sources,
                        response,
                        severity,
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
            unknown_method = call.method_only and call.method == "*"
            if unknown_method:
                gap(CoverageReason.UNSUPPORTED, "HTTP method could not be resolved statically.")
            if call.destination is None or call.path is None:
                gap(
                    CoverageReason.DYNAMIC_DESTINATION,
                    "REST destination or path could not be resolved statically.",
                )
                continue
            if unknown_method:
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
            if call.method_only:
                if call.path_uncertain:
                    gap(
                        CoverageReason.DYNAMIC_DESTINATION,
                        "URI template substitutions are unresolved; only a route-family method candidate can be compared.",
                    )
                if len(matches) > 1:
                    gap(
                        CoverageReason.AMBIGUOUS_SERVICE,
                        "Multiple producer paths match the consumer path.",
                    )
                elif not matches or (
                    call.path_uncertain
                    and _route_family(matches[0].path) != _route_family(call.path)
                ):
                    if not unresolved:
                        gap(
                            CoverageReason.UNKNOWN_SCHEMA,
                            "No unique producer route family matches the consumer path.",
                        )
                elif not unresolved and matches[0].operation is None:
                    if call.path_uncertain:
                        error(
                            f"REST method disagreement candidate: {call.destination} route family {matches[0].path} does not declare {call.method}; URI substitutions remain unresolved.",
                            category="missing operation",
                            severity=Severity.WARNING,
                        )
                    else:
                        error(
                            f"{call.destination} does not declare {call.method} {call.path}.",
                            category="missing operation",
                        )
                continue
            if call.path_uncertain:
                gap(
                    CoverageReason.DYNAMIC_DESTINATION,
                    "Conditional destination/path suffix is symbolic; only a route-family method candidate can be compared.",
                )
                if call.source.startswith("routing:") and not matches and not unresolved:
                    error(
                        f"Routing path candidate: {call.destination} does not declare the observed forwarded prefix {call.path}; incoming suffix remains unknown.",
                        category="missing route",
                        severity=Severity.WARNING,
                    )
                if (
                    call.method != "*"
                    and len(matches) == 1
                    and matches[0].operation is None
                    and not unresolved
                ):
                    error(
                        f"REST method disagreement candidate: {call.destination} route family {call.path} does not declare {call.method}; conditional destination and symbolic path remain uncertain.",
                        category="missing operation",
                        severity=Severity.WARNING,
                    )
                continue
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
            if call.method == "*":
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
            if call.source.startswith("routing:"):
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

            request_issues, request_gaps = compare_request(
                call,
                extracted.dtos,
                operation,
                spec,
                schema_policy_known=policy_sources.get(call.destination or "", False),
            )
            for request_issue in request_issues:
                error(
                    request_issue.message,
                    rule_id=RuleId.REST_REQUEST,
                    category="request shape",
                    message=request_issue.fragments,
                    severity=request_issue.severity,
                    sources=source_excerpt(
                        model.source_files, request_issue.file, request_issue.line, call.source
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
                if call.response_media:
                    selected = {media.strip().lower() for media in call.response_media}
                    if any("*" in media or ";" in media for media in selected):
                        gap(
                            CoverageReason.UNKNOWN_SCHEMA,
                            f"Success response {code} explicit Accept selection is wildcard or parameterized; response media is unresolved.",
                        )
                        continue
                    if not selected.issubset(content):
                        gap(
                            CoverageReason.UNKNOWN_SCHEMA,
                            f"Success response {code} does not establish all explicitly accepted response media.",
                        )
                        continue
                    content = {
                        media: value for media, value in content.items() if media in selected
                    }
                incompatible: list[tuple[str, ResponseComparison | None]] = []
                potential: list[str] = []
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
                        differences, gaps = compare_response(
                            call,
                            extracted.dtos,
                            (schema,),
                            spec,
                            schema_policy_known=policy_sources.get(call.destination or "", False),
                        )
                        issues = tuple(
                            i.message for i in differences if i.severity is Severity.ERROR
                        )
                        potential.extend(
                            i.message for i in differences if i.severity is Severity.WARNING
                        )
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
                # Unselected alternatives cannot establish a response incompatibility.
                if incompatible_media == len(content):
                    for issue, comparison in incompatible:
                        error(issue, response=comparison)
                elif incompatible:
                    gap(
                        CoverageReason.UNKNOWN_SCHEMA,
                        f"Success response {code} media selection is unknown: "
                        + " ".join(issue for issue, _ in incompatible),
                    )
                for issue in dict.fromkeys(potential):
                    error(issue, severity=Severity.WARNING)
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=tuple(findings),
            coverage=tuple(coverage),
            failure_reason=model.provider_failure,
            capabilities=tuple(c for c in extracted.capabilities if c.check_id == self.check_id),
            notes=(
                "Provider evidence: "
                + ", ".join(f"{s}={kind}" for s, kind in sorted(selected_sources.items())),
            ),
        )
