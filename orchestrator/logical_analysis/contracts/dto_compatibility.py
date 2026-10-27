"""Bounded DTO response checking using JavaParser declarations and producer schemas."""

from typing import Any

from orchestrator.core.communication.http import RestOperation
from orchestrator.core.contracts.openapi_schema import SchemaDirection
from orchestrator.core.java.models import JavaDto
from orchestrator.logical_analysis.contracts.wire_compatibility import WireIssue, compare_wire


def compare_response(
    call: RestOperation,
    dtos: tuple[JavaDto, ...],
    schemas: tuple[dict[str, Any], ...],
    spec: dict[str, Any],
    *,
    schema_policy_known: bool = True,
) -> tuple[tuple[WireIssue, ...], tuple[str, ...]]:
    """Project provider responses into the consumer's deserializable wire fields."""
    if not schemas:
        return (), ("Producer success response schemas are missing.",)
    issues: list[WireIssue] = []
    gaps: list[str] = []
    for schema in schemas:
        differences, limits = compare_wire(
            call,
            dtos,
            schema,
            spec,
            SchemaDirection.RESPONSE,
            schema_policy_known=schema_policy_known,
        )
        issues.extend(differences)
        gaps.extend(limits)
    return tuple(dict.fromkeys(issues)), tuple(dict.fromkeys(gaps))


def dto_response(
    call: RestOperation,
    dtos: tuple[JavaDto, ...],
    schemas: tuple[dict[str, Any], ...],
    spec: dict[str, Any],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Retain the original message adapter for existing comparison consumers."""
    issues, gaps = compare_response(call, dtos, schemas, spec)
    return tuple(issue.message for issue in issues), gaps
