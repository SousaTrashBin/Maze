"""Bounded directional comparison of source-owned wire shapes and local schemas."""

import re
from dataclasses import dataclass
from typing import Any

from orchestrator.core.communication.http import RestOperation
from orchestrator.core.contracts.openapi_schema import SchemaDirection
from orchestrator.core.contracts.openapi_schema import resolve_schema as _resolve
from orchestrator.core.java.models import JavaDto, JavaField, JavaType, wire_type
from orchestrator.core.java.serialization import SerializerKind
from orchestrator.core.presentation import ReportFragment

SCALARS = {
    **{name: "string" for name in ("String", "java.lang.String")},
    **{name: "boolean" for name in ("boolean", "Boolean", "java.lang.Boolean")},
    **{
        name: "integer"
        for name in (
            "byte",
            "short",
            "int",
            "long",
            "Byte",
            "Short",
            "Integer",
            "Long",
            "java.lang.Byte",
            "java.lang.Short",
            "java.lang.Integer",
            "java.lang.Long",
        )
    },
    **{
        name: "number"
        for name in ("float", "double", "Float", "Double", "java.lang.Float", "java.lang.Double")
    },
}
COMPOSITION = {"allOf", "oneOf", "anyOf", "not", "if", "then", "else"}
CONSTRAINTS = {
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
    "minItems",
    "maxItems",
    "uniqueItems",
}


@dataclass(frozen=True, slots=True)
class WireIssue:
    message: str
    fragments: tuple[ReportFragment, ...] = ()
    file: str = ""
    line: int = 0


def body_type(name: str) -> JavaType:
    wrapper = re.fullmatch(r"(?:org\.springframework\.http\.)?ResponseEntity<(.+)>", name.strip())
    return wire_type(wrapper[1] if wrapper else name)


def compare_wire(
    call: RestOperation,
    dtos: tuple[JavaDto, ...],
    schema: dict[str, Any],
    spec: dict[str, Any],
    direction: SchemaDirection,
) -> tuple[tuple[WireIssue, ...], tuple[str, ...]]:
    request = direction is SchemaDirection.REQUEST
    label = "request" if request else "response"
    issues: list[WireIssue] = []
    gaps: list[str] = []
    root_type = body_type((call.request_type if request else call.response_type) or "")
    roots = [d for d in dtos if d.service == call.source and d.name == root_type.name]
    if len(roots) == 1 and roots[0].limits:
        return (), roots[0].limits

    def gap(path: str, detail: str) -> None:
        gaps.append(f"{label.capitalize()} field {path}: {detail}" if path else detail)

    def visit(
        shape: JavaType,
        raw: Any,
        path: str,
        seen: frozenset[tuple[str, int]],
        dto: JavaDto | None = None,
        field: JavaField | None = None,
        depth: int = 0,
    ) -> None:
        value = _resolve(raw, spec)
        if (
            value is None
            or not isinstance(value.get("type"), str)
            or COMPOSITION.intersection(value)
        ):
            gap(path, "Wire schema is unresolved or composed.")
            return
        if value.get("readOnly") is True and value.get("writeOnly") is True:
            gap(path, "Contradictory schema access flags.")
            return
        pair = (shape.name, id(value))
        if depth > 64 or pair in seen:
            gap(
                path, "Recursive wire comparison is bounded; complete agreement is not established."
            )
            return
        seen = seen | {pair}
        if shape.kind == "unknown":
            gap(
                path,
                "Consumer DTO declaration is missing or ambiguous; its type is unresolved or generic.",
            )
            return
        if shape.name in {"byte[]", "char[]"}:
            gap(path, "Primitive byte[]/char[] special encoding is outside the wire shape model.")
            return
        kind = "array" if shape.kind == "array" else SCALARS.get(shape.name, "object")
        current: JavaDto | None = None
        if kind == "object":
            candidates = [d for d in dtos if d.service == call.source and d.name == shape.name]
            if len(candidates) != 1:
                gap(path, "Consumer DTO declaration is missing or ambiguous.")
                return
            current = candidates[0]
            if current.serializer in {SerializerKind.OTHER, SerializerKind.UNSUPPORTED}:
                gap(
                    path,
                    "Default Jackson model is inapplicable. "
                    + " ".join(current.serializer_evidence),
                )
                return
            if current.limits:
                for detail in current.limits:
                    gap(path, detail)
                return
            if path and current.serializer is not SerializerKind.JACKSON:
                gap(path, "Nested DTO comparison requires a selected default Jackson model.")
                return
        if kind == "array" and not any(
            d.service == call.source and d.serializer is SerializerKind.JACKSON for d in dtos
        ):
            gap(path, "Collection serialization requires a selected default Jackson model.")
            return
        compatible = kind == value["type"] or (
            kind == ("integer" if request else "number")
            and value["type"] == ("number" if request else "integer")
        )
        if not compatible:
            member = f"{dto.name}.{field.name}" if dto and field else shape.name
            fragments = (
                ReportFragment(f"{call.destination} {label} field "),
                ReportFragment(path or "body", emphasis=True),
                ReportFragment(" ("),
                ReportFragment(value["type"], emphasis=True),
                ReportFragment(") is incompatible with consumer "),
                ReportFragment(member, emphasis=True),
                ReportFragment(" ("),
                ReportFragment(shape.name, emphasis=True),
                ReportFragment(")."),
            )
            issues.append(
                WireIssue(
                    "".join(p.text for p in fragments),
                    fragments,
                    dto.file if dto else "",
                    field.line if field else (dto.line if dto else 0),
                )
            )
            return
        if CONSTRAINTS.intersection(value):
            gap(path, "Values, ranges and schema constraints are not established.")
        if kind == "array":
            assert shape.element is not None
            visit(shape.element, value.get("items"), path + "[]", seen, dto, field, depth + 1)
            return
        if kind != "object":
            return
        assert current is not None
        properties, required = value.get("properties", {}), value.get("required", [])
        if (
            not isinstance(properties, dict)
            or not isinstance(required, list)
            or not all(isinstance(n, str) for n in required)
        ):
            gap(path, "Object properties or required fields are malformed.")
            return
        applicable = {}
        response_owners: dict[str, list[JavaField]] = {}
        if not request:
            for member_field in current.fields:
                if member_field.deserialize is not False:
                    for name in {member_field.property_name, *member_field.aliases}:
                        response_owners.setdefault(name, []).append(member_field)
        uncertain = False
        for member_field in current.fields:
            name = member_field.property_name
            member_path = f"{path}.{name}" if path else name
            eligibility = member_field.serialize if request else member_field.deserialize
            if member_field.jackson and current.serializer is not SerializerKind.JACKSON:
                gap(
                    member_path,
                    "Jackson annotation applicability is unresolved. "
                    + " ".join(current.serializer_evidence),
                )
                uncertain = True
                continue
            if member_field.limits or eligibility is None:
                gap(member_path, " ".join(member_field.limits) or "Wire eligibility is unresolved.")
                uncertain = True
                continue
            if not eligibility:
                continue
            if not request:
                names = {name, *member_field.aliases}.intersection(properties)
                if len(names) > 1 or any(len(response_owners[n]) > 1 for n in names):
                    gap(member_path, "Response property/alias binding is ambiguous.")
                    uncertain = True
                    continue
                if names:
                    name = next(iter(names))
            applicable[name] = member_field
        if request:
            for name in required:
                item = _resolve(properties.get(name), spec)
                member_path = f"{path}.{name}" if path else name
                if item is not None and item.get("readOnly") is True:
                    continue
                if item is None or COMPOSITION.intersection(item) or uncertain:
                    gap(
                        member_path,
                        "Required request field schema or serialization direction is unresolved.",
                    )
                elif name not in applicable:
                    issues.append(
                        WireIssue(
                            f"{call.destination} requires request field {member_path}, absent from consumer DTO {current.name}.",
                            file=current.file,
                            line=current.line,
                        )
                    )
        for name, member_field in applicable.items():
            member_path = f"{path}.{name}" if path else name
            item = _resolve(properties.get(name), spec)
            if item is None:
                if not request or value.get("additionalProperties") is False:
                    gap(
                        member_path,
                        "Producer presence or whether an undeclared field is emitted cannot be established.",
                    )
                continue
            if item.get("readOnly" if request else "writeOnly") is True:
                gap(member_path, "Property is outside the producer's applicable schema direction.")
                continue
            member_shape = member_field.shape or body_type(member_field.type)
            visit(member_shape, item, member_path, seen, current, member_field, depth + 1)
            if (
                not request
                and member_field.type
                in {"boolean", "byte", "short", "int", "long", "float", "double"}
                and name not in required
            ):
                gap(member_path, "Producer does not guarantee primitive DTO field presence.")

    visit(root_type, schema, "", frozenset())
    gaps.append(
        "Wire field presence, nullability, value constraints, deserializer coercion and runtime serializer behavior are not established."
    )
    return tuple(dict.fromkeys(issues)), tuple(dict.fromkeys(gaps))
