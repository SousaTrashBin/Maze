"""Directional compatibility rules; raw OpenAPI schemas retain their external structure."""

from enum import StrEnum
from typing import Any

from orchestrator.core.models import Severity, Violation
from orchestrator.core.rules import RuleId

type OpenApiDocument = dict[str, Any]


class SchemaDirection(StrEnum):
    REQUEST = "request"
    RESPONSE = "response"


METHODS = {"get", "put", "post", "delete", "patch", "head", "options", "trace"}


class OpenApiCompatibility:
    """Partial directional compatibility checker for decoded OpenAPI documents."""

    def __init__(self) -> None:
        self._violations: list[Violation] = []

    def _report(
        self, service: str, location: str, message: str, severity: Severity = Severity.ERROR
    ) -> None:
        self._violations.append(
            Violation(
                severity=severity,
                rule_id=RuleId.OPENAPI_COMPATIBILITY,
                file=f"{service} OpenAPI Spec",
                line_number=0,
                line_content=location,
                issue=message,
            )
        )

    def _resolve(self, schema: Any, doc: OpenApiDocument, seen: tuple[str, ...] = ()) -> Any:
        if not isinstance(schema, dict):
            return schema
        ref = schema.get("$ref")
        if not ref:
            return schema
        if ref in seen:
            return {"$recursive": ref}
        if not ref.startswith("#/"):
            raise ValueError("External $ref needs local bundling before comparison.")
        value = doc
        for part in ref[2:].split("/"):
            value = value[part.replace("~1", "/").replace("~0", "~")]
        return self._resolve(value, doc, (*seen, ref))

    def _compare_schema(
        self,
        old: Any,
        new: Any,
        old_doc: OpenApiDocument,
        new_doc: OpenApiDocument,
        service: str,
        location: str,
        direction: SchemaDirection,
        seen: frozenset[tuple[int, int]] = frozenset(),
    ) -> None:
        old, new = (self._resolve(old, old_doc), self._resolve(new, new_doc))
        if not isinstance(old, dict) or not isinstance(new, dict):
            if old != new:
                self._report(
                    service,
                    location,
                    "Boolean or malformed schema changed; review compatibility.",
                    Severity.WARNING,
                )
            return
        pair = (id(old), id(new))
        if pair in seen:
            return
        seen = seen | {pair}
        for key in ("type", "format"):
            if old.get(key) != new.get(key):
                self._report(service, location, f"Contract schema {key} changed.")
        old_enum, new_enum = (old.get("enum"), new.get("enum"))
        if (
            direction is SchemaDirection.REQUEST
            and new_enum is not None
            and (old_enum is None or any(x not in new_enum for x in old_enum))
        ):
            self._report(service, location, "Request enum accepts fewer values.")
        if (
            direction is not SchemaDirection.REQUEST
            and old_enum is not None
            and (new_enum is None or any(x not in old_enum for x in new_enum))
        ):
            self._report(
                service, location, "Response enum can produce values unknown to existing consumers."
            )
        old_required, new_required = (set(old.get("required", [])), set(new.get("required", [])))
        if (
            new_required - old_required
            if direction is SchemaDirection.REQUEST
            else old_required - new_required
        ):
            self._report(
                service,
                location,
                "Required request fields added."
                if direction is SchemaDirection.REQUEST
                else "Required response guarantees removed.",
            )
        old_props, new_props = (old.get("properties", {}), new.get("properties", {}))
        for name, schema in old_props.items():
            if name not in new_props:
                if (
                    direction is not SchemaDirection.REQUEST
                    or new.get("additionalProperties") is False
                ):
                    self._report(service, location + "/" + name, "Schema property removed.")
            else:
                self._compare_schema(
                    schema,
                    new_props[name],
                    old_doc,
                    new_doc,
                    service,
                    location + "/" + name,
                    direction,
                    seen,
                )
        if "items" in old and "items" in new:
            self._compare_schema(
                old["items"],
                new["items"],
                old_doc,
                new_doc,
                service,
                location + "/items",
                direction,
                seen,
            )
        for key in (
            "allOf",
            "oneOf",
            "anyOf",
            "not",
            "additionalProperties",
            "nullable",
            "minimum",
            "maximum",
            "minLength",
            "maxLength",
            "pattern",
            "minItems",
            "maxItems",
            "exclusiveMinimum",
            "exclusiveMaximum",
            "readOnly",
            "writeOnly",
            "$recursive",
        ):
            if old.get(key) != new.get(key):
                self._report(
                    service,
                    location,
                    f"Schema constraint {key} changed; compatibility requires review.",
                    Severity.WARNING,
                )

    def _parameters(
        self, path_item: OpenApiDocument, operation: OpenApiDocument, doc: OpenApiDocument
    ) -> dict[tuple[str, str], OpenApiDocument]:
        items = {}
        for item in path_item.get("parameters", []) + operation.get("parameters", []):
            item = self._resolve(item, doc)
            items[item["in"], item["name"]] = item
        return items

    def compare(
        self, baseline: dict[str, OpenApiDocument], current: dict[str, OpenApiDocument]
    ) -> tuple[Violation, ...]:
        self._violations.clear()
        for service, old in baseline.items():
            if service not in current:
                self._report(service, "", "Baseline service specification is missing from target.")
                continue
            new = current[service]
            for path, old_path in old["paths"].items():
                if path not in new["paths"]:
                    self._report(service, path, "API path removed.")
                    continue
                old_path, new_path = (
                    self._resolve(old_path, old),
                    self._resolve(new["paths"][path], new),
                )
                for method in METHODS & old_path.keys():
                    location = f"{method.upper()} {path}"
                    if method not in new_path:
                        self._report(service, location, "API operation removed.")
                        continue
                    old_op, new_op = (old_path[method], new_path[method])
                    before = self._parameters(old_path, old_op, old)
                    after = self._parameters(new_path, new_op, new)
                    for key, parameter in after.items():
                        if parameter.get("required") and (not before.get(key, {}).get("required")):
                            self._report(service, location, f"Required parameter added: {key}.")
                        if key in before:
                            self._compare_schema(
                                before[key].get("schema", {}),
                                parameter.get("schema", {}),
                                old,
                                new,
                                service,
                                location + str(key),
                                SchemaDirection.REQUEST,
                            )
                    for key in before.keys() - after.keys():
                        self._report(
                            service,
                            location,
                            f"Parameter removed: {key}; consumer usage requires review.",
                            Severity.WARNING,
                        )
                    old_body, new_body = (
                        self._resolve(old_op.get("requestBody", {}), old),
                        self._resolve(new_op.get("requestBody", {}), new),
                    )
                    if new_body.get("required") and (not old_body.get("required")):
                        self._report(service, location, "Request body became required.")
                    for media, body in old_body.get("content", {}).items():
                        if media not in new_body.get("content", {}):
                            self._report(service, location, f"Request media type removed: {media}.")
                        else:
                            self._compare_schema(
                                body.get("schema", {}),
                                new_body["content"][media].get("schema", {}),
                                old,
                                new,
                                service,
                                location + "/request",
                                SchemaDirection.REQUEST,
                            )
                    for status, response in old_op.get("responses", {}).items():
                        if status not in new_op.get("responses", {}):
                            self._report(service, location, f"Response status removed: {status}.")
                            continue
                        response = self._resolve(response, old)
                        replacement = self._resolve(new_op["responses"][status], new)
                        for media, body in response.get("content", {}).items():
                            if media not in replacement.get("content", {}):
                                self._report(
                                    service, location, f"Response media type removed: {media}."
                                )
                            else:
                                self._compare_schema(
                                    body.get("schema", {}),
                                    replacement["content"][media].get("schema", {}),
                                    old,
                                    new,
                                    service,
                                    location + "/response/" + str(status),
                                    SchemaDirection.RESPONSE,
                                )
                    for option in ("security", "servers"):
                        if old_op.get(option, old.get(option)) != new_op.get(
                            option, new.get(option)
                        ):
                            self._report(
                                service,
                                location,
                                f"Operation {option} changed; review consumers.",
                                Severity.WARNING,
                            )
        return tuple(self._violations)
