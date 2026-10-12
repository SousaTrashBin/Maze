"""Directional, bounded comparison of client bodies to producer request schemas."""

from dataclasses import dataclass
from typing import Any

from orchestrator.core.java_facts import JavaDto
from orchestrator.core.presentation import ReportFragment
from orchestrator.core.rest import RestOperation
from orchestrator.logical_analysis.contract_analysis.dto_compatibility import SCALARS
from orchestrator.logical_analysis.contract_analysis.rest_compatibility import _resolve

_COMPOSITION = {"allOf", "oneOf", "anyOf", "not", "if", "then", "else"}
_CONSTRAINTS = {
    "enum",
    "const",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
    "minLength",
    "maxLength",
    "pattern",
    "format",
}


@dataclass(frozen=True, slots=True)
class RequestIssue:
    message: str
    fragments: tuple[ReportFragment, ...] = ()
    file: str = ""
    line: int = 0


def _type_issue(
    fragments: tuple[ReportFragment, ...],
    *,
    file: str = "",
    line: int = 0,
) -> RequestIssue:
    return RequestIssue("".join(part.text for part in fragments), fragments, file, line)


def _shape(java_type: str, schema: dict[str, Any]) -> tuple[bool | None, tuple[str, ...]]:
    kind = SCALARS.get(java_type)
    if kind is None or not isinstance(schema.get("type"), str) or _COMPOSITION.intersection(schema):
        return None, ("Request scalar shape is unresolved or composed.",)
    # A producer number can accept an integer; the reverse direction is unsafe.
    compatible = kind == schema["type"] or kind == "integer" and schema["type"] == "number"
    gaps: list[str] = []
    if _CONSTRAINTS.intersection(schema):
        gaps.append("Request values, ranges and schema constraints are not established.")
    return compatible, tuple(gaps)


def _compare(
    call: RestOperation, dtos: tuple[JavaDto, ...], schema: dict[str, Any], spec: dict[str, Any]
) -> tuple[tuple[RequestIssue, ...], tuple[str, ...]]:
    name = call.request_type or ""
    if name in {"String", "java.lang.String"}:
        return (), (
            "String request conversion may send raw text; JSON serialization is not established.",
        )
    if name in SCALARS:
        compatible, scalar_gaps = _shape(name, schema)
        scalar_issues = (
            ()
            if compatible is not False
            else (
                _type_issue(
                    (
                        ReportFragment(f"{call.destination} request schema ("),
                        ReportFragment(schema["type"], emphasis=True),
                        ReportFragment(") is incompatible with consumer body "),
                        ReportFragment(name, emphasis=True),
                        ReportFragment("."),
                    )
                ),
            )
        )
        return scalar_issues, (
            *scalar_gaps,
            "Request value nullability and numeric representation are not established.",
        )
    candidates = [d for d in dtos if d.service == call.source and d.name == name]
    if len(candidates) != 1:
        return (), ("Consumer request DTO declaration is missing, generic or ambiguous.",)
    dto = candidates[0]
    if dto.limits:
        return (), dto.limits
    if schema.get("type") != "object" or _COMPOSITION.intersection(schema):
        return (), ("Request DTO comparison requires a plain object schema.",)
    properties = schema.get("properties", {})
    required = schema.get("required", [])
    if (
        not isinstance(properties, dict)
        or not isinstance(required, list)
        or not all(isinstance(n, str) for n in required)
    ):
        return (), ("Producer request object properties or required fields are malformed.",)
    issues: list[RequestIssue] = []
    gaps: list[str] = []
    fields = {f.name for f in dto.fields}
    for field_name in required:
        value = _resolve(properties.get(field_name), spec)
        if value is None or value.get("readOnly") or _COMPOSITION.intersection(value):
            gaps.append(
                f"Required request field {field_name} schema or serialization direction is unresolved."
            )
        elif field_name not in fields:
            issues.append(
                RequestIssue(
                    f"{call.destination} requires request field {field_name}, absent from consumer DTO {dto.name}."
                )
            )
    for field in dto.fields:
        value = _resolve(properties.get(field.name), spec)
        if value is None:
            if schema.get("additionalProperties") is False:
                gaps.append(
                    f"Producer rejects undeclared request field {field.name}; whether it is serialized is unknown."
                )
            continue
        if value.get("readOnly"):
            gaps.append(
                f"Request field {field.name} is read-only in the producer schema; serialization is unknown."
            )
            continue
        compatible, limits = _shape(field.type, value)
        gaps.extend(f"Request field {field.name}: {g}" for g in limits)
        if compatible is False:
            issues.append(
                _type_issue(
                    (
                        ReportFragment(f"{call.destination} request field "),
                        ReportFragment(field.name, emphasis=True),
                        ReportFragment(" ("),
                        ReportFragment(value["type"], emphasis=True),
                        ReportFragment(") is incompatible with consumer "),
                        ReportFragment(f"{dto.name}.{field.name}", emphasis=True),
                        ReportFragment(" ("),
                        ReportFragment(field.type, emphasis=True),
                        ReportFragment(")."),
                    ),
                    file=dto.file,
                    line=field.line,
                )
            )
    gaps.append(
        "Request DTO field presence, nullability, value constraints and custom serializer behavior are not established."
    )
    return tuple(issues), tuple(dict.fromkeys(gaps))


def compare_request(
    call: RestOperation, dtos: tuple[JavaDto, ...], operation: dict[str, Any], spec: dict[str, Any]
) -> tuple[tuple[RequestIssue, ...], tuple[str, ...]]:
    """Compare client-to-server shapes without inferring runtime values or converters."""
    if "requestBody" not in operation:
        if call.method in {"POST", "PUT", "PATCH"} and call.request_present is None:
            return (), ("Consumer request body binding is not established.",)
        if call.request_present:
            return (), ("Consumer sends a body without a declared producer request schema.",)
        return (), ()
    body = _resolve(operation["requestBody"], spec)
    if body is None:
        return (), ("Producer request body cannot be resolved.",)
    if call.request_present is False:
        if body.get("required") is True:
            return (
                RequestIssue(
                    f"{call.destination} requires a request body for {call.method} {call.path}, but the consumer declares none."
                ),
            ), ()
        return (), ()
    if call.request_present is None or call.request_type is None:
        return (), ("Consumer request body presence or type is unresolved.",)
    content = body.get("content")
    if not isinstance(content, dict) or not content:
        return (), ("Producer request body media and schemas are unresolved.",)
    if not call.request_media:
        return (), (
            "Consumer request media selection is unknown; default converters are not inferred.",
        )
    selected = {m.split(";", 1)[0].strip().lower() for m in call.request_media}
    if any(m == "*/*" or "*" in m for m in selected):
        return (), ("Consumer request media selection includes an unresolved wildcard.",)
    issues: list[RequestIssue] = []
    gaps: list[str] = []
    for media in sorted(selected):
        if media != "application/json" and not media.endswith("+json"):
            gaps.append(f"Request media {media} is outside bounded JSON body comparison.")
            continue
        value = content.get(media)
        schema = _resolve(value.get("schema"), spec) if isinstance(value, dict) else None
        if schema is None:
            gaps.append(f"Producer request schema for {media} is missing or unresolved.")
            continue
        differences, limits = _compare(call, dtos, schema, spec)
        issues.extend(differences)
        gaps.extend(limits)
    # Multiple possible media selections do not establish an incompatible choice.
    if len(selected) > 1 and issues:
        gaps.append(
            "Request media alternatives are unresolved: " + " ".join(i.message for i in issues)
        )
        issues = []
    return tuple(dict.fromkeys(issues)), tuple(dict.fromkeys(gaps))


def request_compatibility(
    call: RestOperation, dtos: tuple[JavaDto, ...], operation: dict[str, Any], spec: dict[str, Any]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Keep the original message/coverage interface for comparison consumers."""
    issues, gaps = compare_request(call, dtos, operation, spec)
    return tuple(issue.message for issue in issues), gaps
