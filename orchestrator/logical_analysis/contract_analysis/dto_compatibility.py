"""Bounded DTO response checking using JavaParser declarations and producer schemas."""

from typing import Any

from orchestrator.core.java_facts import JavaDto
from orchestrator.core.rest import RestOperation
from orchestrator.logical_analysis.contract_analysis.openapi_compatibility import SchemaDirection
from orchestrator.logical_analysis.contract_analysis.wire_compatibility import SCALARS as SCALARS
from orchestrator.logical_analysis.contract_analysis.wire_compatibility import compare_wire


def dto_response(
    call: RestOperation,
    dtos: tuple[JavaDto, ...],
    schemas: tuple[dict[str, Any], ...],
    spec: dict[str, Any],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Project provider responses into the consumer's deserializable wire fields."""
    if not schemas:
        return (), ("Producer success response schemas are missing.",)
    issues: list[str] = []
    gaps: list[str] = []
    for schema in schemas:
        differences, limits = compare_wire(call, dtos, schema, spec, SchemaDirection.RESPONSE)
        issues.extend(issue.message for issue in differences)
        gaps.extend(limits)
    return tuple(dict.fromkeys(issues)), tuple(dict.fromkeys(gaps))
