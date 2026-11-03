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
from orchestrator.core.results import Severity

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
    severity: Severity = Severity.ERROR


PRIMITIVES = frozenset({"boolean", "byte", "short", "int", "long", "float", "double", "char"})


def _wire_schema(raw: Any, spec: dict[str, Any]) -> tuple[dict[str, Any] | None, bool | None]:
    """Normalize only versioned null syntax; reference siblings cannot be discarded."""
    visited: set[str] = set()
    value = raw
    while isinstance(value, dict) and "$ref" in value:
        reference = value["$ref"]
        if len(value) != 1 or not isinstance(reference, str) or reference in visited:
            return None, None
        visited.add(reference)
        if not reference.startswith("#/"):
            return None, None
        value = spec
        for part in reference[2:].split("/"):
            value = (
                value.get(part.replace("~1", "/").replace("~0", "~"))
                if isinstance(value, dict)
                else None
            )
    if not isinstance(value, dict):
        return None, None
    version = spec.get("openapi", "")
    if not isinstance(version, str):
        return None, None
    if value.get("$schema") or spec.get("jsonSchemaDialect"):
        return None, None
    kind = value.get("type")
    if version.startswith("3.1."):
        if isinstance(kind, list):
            if (
                len(kind) != 2
                or not all(isinstance(k, str) for k in kind)
                or len(set(kind)) != 2
                or "null" not in kind
            ):
                return None, None
            return {**value, "type": next(k for k in kind if k != "null")}, True
        return value, kind == "null"
    if version.startswith("3.0."):
        if (
            not isinstance(kind, str)
            or kind == "null"
            or type(value.get("nullable", False)) is not bool
        ):
            return None, None
        return value, value.get("nullable", False)
    return (value, None) if isinstance(kind, str) and kind != "null" else (None, None)


def body_type(name: str) -> JavaType:
    wrapper = re.fullmatch(r"(?:org\.springframework\.http\.)?ResponseEntity<(.+)>", name.strip())
    return wire_type(wrapper[1] if wrapper else name)


def compare_wire(
    call: RestOperation,
    dtos: tuple[JavaDto, ...],
    schema: dict[str, Any],
    spec: dict[str, Any],
    direction: SchemaDirection,
    *,
    schema_policy_known: bool = True,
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

    def applicable_fields(
        current: JavaDto, properties: dict[str, Any], path: str
    ) -> tuple[dict[str, JavaField], bool]:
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
        return applicable, uncertain

    def visit_object(
        current: JavaDto,
        value: dict[str, Any],
        nullable: bool | None,
        path: str,
        seen: frozenset[tuple[str, int]],
        depth: int,
        certain: bool,
    ) -> None:
        properties, required = value.get("properties", {}), value.get("required", [])
        if (
            not isinstance(properties, dict)
            or not isinstance(required, list)
            or not all(isinstance(n, str) for n in required)
        ):
            gap(path, "Object properties or required fields are malformed.")
            return
        applicable, uncertain = applicable_fields(current, properties, path)
        if not request and (
            current.ignores_unknown is not True or current.serializer is not SerializerKind.JACKSON
        ):
            if set(properties) - set(applicable):
                gap(path, "Consumer handling of extra response properties is unresolved.")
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
            primitive = member_field.type in PRIMITIVES
            policy_known = (
                schema_policy_known
                and current.serializer is SerializerKind.JACKSON
                and nullable is not None
            )
            if item is None:
                if policy_known and value.get("additionalProperties") is False:
                    if request and member_field.omit_null is not None:
                        issues.append(
                            WireIssue(
                                f"{call.destination} excludes extra request property {member_path} emitted by consumer DTO {current.name}.",
                                file=current.file,
                                line=member_field.line,
                                severity=Severity.ERROR
                                if certain and (primitive or member_field.omit_null is False)
                                else Severity.WARNING,
                            )
                        )
                        continue
                    if not request and member_field.required_on_input is True:
                        issues.append(
                            WireIssue(
                                f"{call.destination} response omits required consumer field {member_path}.",
                                file=current.file,
                                line=member_field.line,
                                severity=Severity.ERROR if certain else Severity.WARNING,
                            )
                        )
                        continue
                    if not request and member_field.required_on_input is False:
                        continue
                if not request or value.get("additionalProperties") is False:
                    gap(
                        member_path,
                        "Producer presence or whether an undeclared field is emitted cannot be established.",
                    )
                continue
            if item.get("readOnly" if request else "writeOnly") is True:
                gap(member_path, "Property is outside the producer's applicable schema direction.")
                continue
            if policy_known:
                if (
                    request
                    and not primitive
                    and member_field.omit_null is True
                    and name in required
                ):
                    issues.append(
                        WireIssue(
                            f"Potential request mismatch: required field {member_path} may be omitted for null.",
                            file=current.file,
                            line=member_field.line,
                            severity=Severity.WARNING,
                        )
                    )
                if not request and member_field.required_on_input is True and name not in required:
                    issues.append(
                        WireIssue(
                            f"Potential response mismatch: required consumer field {member_path} may be absent.",
                            file=current.file,
                            line=member_field.line,
                            severity=Severity.WARNING,
                        )
                    )
            member_shape = member_field.shape or body_type(member_field.type)
            member_schema, member_nullable = _wire_schema(properties[name], spec)
            member_certain = (
                certain
                and name in required
                and (
                    member_schema is not None
                    and member_schema.get("type") not in ("object", "array")
                    or member_nullable is False
                )
            )
            visit(
                member_shape,
                properties[name],
                member_path,
                seen,
                current,
                member_field,
                depth + 1,
                member_certain,
            )
            if (
                not request
                and member_field.type
                in {"boolean", "byte", "short", "int", "long", "float", "double"}
                and name not in required
                and current.serializer is not SerializerKind.JACKSON
            ):
                gap(member_path, "Producer does not guarantee primitive DTO field presence.")

    def visit(
        shape: JavaType,
        raw: Any,
        path: str,
        seen: frozenset[tuple[str, int]],
        dto: JavaDto | None = None,
        field: JavaField | None = None,
        depth: int = 0,
        certain: bool = True,
    ) -> None:
        value, nullable = _wire_schema(raw, spec)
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
        if kind == "object" and nullable is True:
            certain = False
        if not request and field is not None and value["type"] == "null":
            if not schema_policy_known:
                gap(path, "Generated contracts do not establish null acceptance policy.")
                return
            if dto is not None and dto.serializer is SerializerKind.JACKSON:
                if field.rejects_null is True:
                    issues.append(
                        WireIssue(
                            f"{call.destination} response field {path} is null, rejected by consumer {dto.name}.{field.name}.",
                            file=dto.file,
                            line=field.line,
                            severity=Severity.ERROR if certain else Severity.WARNING,
                        )
                    )
                elif field.rejects_null is None:
                    gap(path, "Consumer null acceptance policy is unresolved.")
            else:
                gap(path, "Consumer null acceptance requires a selected Jackson model.")
            return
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
        if (
            schema_policy_known
            and field is not None
            and dto is not None
            and dto.serializer is SerializerKind.JACKSON
        ):
            if nullable is None:
                gap(path, "Schema version or nullability policy is unresolved.")
            elif request and field.type not in PRIMITIVES:
                if field.omit_null is None:
                    gap(path, "Request null emission/omission policy is unresolved.")
                elif field.omit_null is False and not nullable:
                    issues.append(
                        WireIssue(
                            f"Potential request mismatch: {path} may emit null excluded by {call.destination}'s schema.",
                            file=dto.file,
                            line=field.line,
                            severity=Severity.WARNING,
                        )
                    )
            elif not request and nullable:
                if field.rejects_null is True:
                    issues.append(
                        WireIssue(
                            f"Potential response mismatch: {path} permits null rejected by consumer {dto.name}.{field.name}.",
                            file=dto.file,
                            line=field.line,
                            severity=Severity.WARNING,
                        )
                    )
                elif field.rejects_null is None:
                    gap(path, "Consumer null acceptance policy is unresolved.")
        if CONSTRAINTS.intersection(value):
            gap(path, "Values, ranges and schema constraints are not established.")
        if kind == "array":
            assert shape.element is not None
            visit(shape.element, value.get("items"), path + "[]", seen, dto, None, depth + 1, False)
            return
        if kind != "object":
            return
        assert current is not None
        visit_object(current, value, nullable, path, seen, depth, certain)

    visit(root_type, schema, "", frozenset())
    gaps.append(
        "Actual wire values, unmodeled presence/nullability policies, value constraints, deserializer coercion and runtime serializer selection are not established."
        if schema_policy_known
        else "Generated contract presence/nullability policy, actual wire values, constraints and runtime conversion are not established."
    )
    return tuple(dict.fromkeys(issues)), tuple(dict.fromkeys(gaps))
