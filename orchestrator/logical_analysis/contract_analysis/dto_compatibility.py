"""Bounded DTO response checking using JavaParser declarations and producer schemas."""

import re
from typing import Any

from orchestrator.core.java_facts import JavaDto
from orchestrator.core.rest import RestOperation
from orchestrator.logical_analysis.contract_analysis.rest_compatibility import _resolve

SCALARS = {
    "java.lang.String": "string",
    "String": "string",
    "boolean": "boolean",
    "java.lang.Boolean": "boolean",
    "Boolean": "boolean",
    "byte": "integer",
    "short": "integer",
    "int": "integer",
    "long": "integer",
    "Integer": "integer",
    "Long": "integer",
    "java.lang.Integer": "integer",
    "java.lang.Long": "integer",
    "float": "number",
    "double": "number",
    "Double": "number",
    "Float": "number",
    "java.lang.Double": "number",
    "java.lang.Float": "number",
}


def dto_response(
    call: RestOperation,
    dtos: tuple[JavaDto, ...],
    schemas: tuple[dict[str, Any], ...],
    spec: dict[str, Any],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Compare declared scalar fields; presence/nullability guarantees remain unknown."""
    name = (call.response_type or "").strip()
    wrapper = re.fullmatch(r"(?:[\w.]+\.)?ResponseEntity<\s*([\w.]+)\s*>", name)
    if wrapper:
        name = wrapper[1]
    candidates = [dto for dto in dtos if dto.service == call.source and dto.name == name]
    if len(candidates) != 1:
        return (), ("Consumer DTO declaration is missing or ambiguous.",)
    dto = candidates[0]
    if dto.limits:
        return (), dto.limits
    if not schemas:
        return (), ("Producer success response schemas are missing.",)
    issues = []
    gaps = []
    for schema in schemas:
        if schema.get("type") != "object" or any(
            key in schema for key in ("allOf", "oneOf", "anyOf", "not")
        ):
            gaps.append("DTO comparison requires a plain object response schema.")
            continue
        properties = schema.get("properties", {})
        if not isinstance(properties, dict):
            gaps.append("Producer object properties are malformed.")
            continue
        for field in dto.fields:
            kind = SCALARS.get(field.type)
            value = _resolve(properties.get(field.name), spec)
            if kind is None or value is None or not isinstance(value.get("type"), str):
                gaps.append(
                    f"DTO field {field.name} type or producer presence cannot be established."
                )
                continue
            compatible = {kind, "integer"} if kind == "number" else {kind}
            if value["type"] not in compatible:
                issues.append(
                    f"{call.destination} response field {field.name} ({value['type']}) is incompatible with consumer {dto.name}.{field.name} ({field.type})."
                )
            if field.type in {
                "boolean",
                "byte",
                "short",
                "int",
                "long",
                "float",
                "double",
            } and field.name not in schema.get("required", []):
                gaps.append(
                    f"Producer does not guarantee primitive DTO field {field.name} is present."
                )
        gaps.append(
            "DTO nullability, numeric ranges, deserializer coercion and unknown-property policy are not established."
        )
    return tuple(dict.fromkeys(issues)), tuple(dict.fromkeys(gaps))
