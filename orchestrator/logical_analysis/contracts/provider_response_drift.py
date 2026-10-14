"""Qualified provider scalar declarations versus documentation, not runtime output."""

from dataclasses import dataclass
from typing import Any

from orchestrator.core.java.models import JavaEndpoint

_TYPES = {
    "java.lang.String": "string",
    "boolean": "boolean",
    "java.lang.Boolean": "boolean",
    **{
        name: "integer"
        for name in (
            "byte",
            "short",
            "int",
            "long",
            "java.lang.Byte",
            "java.lang.Short",
            "java.lang.Integer",
            "java.lang.Long",
        )
    },
    **{name: "number" for name in ("float", "double", "java.lang.Float", "java.lang.Double")},
}
_UNSUPPORTED = {
    "allOf",
    "oneOf",
    "anyOf",
    "not",
    "if",
    "then",
    "else",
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
    "nullable",
    "$dynamicRef",
}


@dataclass(frozen=True, slots=True)
class ScalarResponseDrift:
    source_type: str
    declared_type: str
    status: str = "200"
    media: str = "application/json"
    schema_path: str = "responses/200/content/application~1json/schema/type"


def _resolve_scalar_input(value: Any, document: dict[str, Any]) -> dict[str, Any] | None:
    """Every reference hop must be pure; never discard conjunctive siblings."""
    visited: set[str] = set()
    while isinstance(value, dict) and "$ref" in value:
        reference = value["$ref"]
        if (
            len(value) != 1
            or not isinstance(reference, str)
            or not reference.startswith("#/")
            or reference in visited
        ):
            return None
        visited.add(reference)
        value = document
        for part in reference[2:].split("/"):
            value = (
                value.get(part.replace("~1", "/").replace("~0", "~"))
                if isinstance(value, dict)
                else None
            )
    return value if isinstance(value, dict) else None


def _scalar(operation: dict[str, Any], document: dict[str, Any]) -> str | None:
    responses = operation.get("responses")
    if not isinstance(responses, dict):
        return None
    response = _resolve_scalar_input(responses.get("200"), document)
    if response is None:
        return None
    content = response.get("content")
    if not isinstance(content, dict) or set(content) != {"application/json"}:
        return None
    media = content["application/json"]
    if not isinstance(media, dict):
        return None
    raw = media.get("schema")
    if not isinstance(raw, dict) or "$ref" in raw and len(raw) != 1:
        return None
    schema = _resolve_scalar_input(raw, document)
    if (
        schema is None
        or _UNSUPPORTED.intersection(schema)
        or set(schema) - {"type", "title", "description", "example", "examples", "deprecated"}
    ):
        return None
    kind = schema.get("type")
    return (
        kind
        if isinstance(kind, str) and kind in {"string", "boolean", "integer", "number"}
        else None
    )


def compare_scalar_response(
    endpoint: JavaEndpoint,
    generated_operation: dict[str, Any],
    declared_operation: dict[str, Any],
    generated_document: dict[str, Any],
    declared_document: dict[str, Any],
) -> tuple[tuple[ScalarResponseDrift, ...], tuple[str, ...]]:
    if (
        endpoint.uncertain
        or endpoint.methods is None
        or endpoint.response_media != ("application/json",)
    ):
        return (), ("Qualified single-JSON response declaration is unavailable.",)
    source = _TYPES.get(endpoint.response_type or "")
    if source is None:
        return (), ("Provider return declaration is outside the scalar model.",)
    generated = _scalar(generated_operation, generated_document)
    declared = _scalar(declared_operation, declared_document)
    if generated != source:
        return (), ("Generated scalar response does not match qualified source declaration.",)
    if declared is None:
        return (), ("Declared 200 JSON scalar schema is missing, composed or constrained.",)
    if source == declared or source == "integer" and declared == "number":
        return (), ()
    return (ScalarResponseDrift(source, declared),), ()
