"""JavaParser DTO facts, scoped per service and immutable across analysis jobs."""

from __future__ import annotations

import json
import re
import tempfile
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from orchestrator.core.cache import CURRENT_EXTRACTION
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.java_inputs import (
    JavaAnalysisInputs,
    dependency_coverage,
    source_inputs,
    validate_dependencies,
    verify_inputs,
)
from orchestrator.core.scanner import ScanError
from orchestrator.core.serialization import SerializerKind, serializer_context
from orchestrator.core.services import Service, owner
from orchestrator.core.toolchain import run_tool


@dataclass(frozen=True, slots=True)
class JavaType:
    kind: str
    name: str
    element: JavaType | None = None

    def __post_init__(self) -> None:
        if (
            self.kind not in {"named", "array", "unknown"}
            or not isinstance(self.name, str)
            or not self.name
            or (self.kind == "array") != isinstance(self.element, JavaType)
        ):
            raise ValueError("Invalid Java wire type")

    @classmethod
    def parse(cls, value: Any, depth: int = 0) -> JavaType:
        if depth > 64 or not isinstance(value, dict) or set(value) != {"kind", "name", "element"}:
            raise ValueError("Malformed Java wire type")
        return cls(
            value["kind"],
            value["name"],
            cls.parse(value["element"], depth + 1) if value["element"] is not None else None,
        )


def wire_type(name: str, depth: int = 0) -> JavaType:
    """Normalize only resolved concrete names and supported array/List/Set spellings."""
    name = name.strip()
    if depth >= 64 or name.startswith("?") or not name:
        return JavaType("unknown", name or "unresolved")
    if name.endswith("[]"):
        return JavaType("array", name, wire_type(name[:-2], depth + 1))
    collection = re.fullmatch(r"java\.util\.(?:List|Set)<(.+)>", name)
    if collection:
        nesting = 0
        for character in collection[1]:
            if character == "," and nesting == 0:
                break
            nesting += (character == "<") - (character == ">")
            if nesting < 0:
                break
        else:
            if nesting == 0:
                return JavaType("array", name, wire_type(collection[1], depth + 1))
    if not re.fullmatch(r"[\w.$]+", name) or name in {"java.util.List", "java.util.Set"}:
        return JavaType("unknown", name)
    return JavaType("named", name)


def shape_agrees(actual: JavaType, expected: JavaType) -> bool:
    if actual.name != expected.name:
        return False
    if actual.kind == "unknown":
        return True
    if actual.kind != expected.kind:
        return False
    return actual.element is None or (
        expected.element is not None and shape_agrees(actual.element, expected.element)
    )


@dataclass(frozen=True, slots=True)
class JavaField:
    name: str
    type: str
    line: int
    wire_name: str = ""
    serialize: bool | None = True
    deserialize: bool | None = True
    jackson: bool = False
    shape: JavaType | None = None
    limits: tuple[str, ...] = ()

    @property
    def property_name(self) -> str:
        return self.wire_name or self.name

    @classmethod
    def parse(cls, value: Any) -> JavaField:
        if (
            not isinstance(value, dict)
            or set(value)
            != {
                "name",
                "type",
                "line",
                "wire_name",
                "serialize",
                "deserialize",
                "jackson",
                "shape",
                "limits",
            }
            or not all(
                isinstance(value[k], str) and value[k] for k in ("name", "type", "wire_name")
            )
            or type(value["line"]) is not int
            or value["line"] < 1
            or any(
                value[k] is not None and type(value[k]) is not bool
                for k in ("serialize", "deserialize")
            )
            or type(value["jackson"]) is not bool
            or not isinstance(value["limits"], list)
            or not all(isinstance(v, str) and v for v in value["limits"])
        ):
            raise ValueError("Malformed Java wire field")
        shape = JavaType.parse(value["shape"])
        if (
            not shape_agrees(shape, wire_type(value["type"]))
            or (
                not value["jackson"]
                and not value["limits"]
                and (
                    value["wire_name"] != value["name"]
                    or value["serialize"] is not True
                    or value["deserialize"] is not True
                )
            )
            or (
                not value["limits"] and (value["serialize"] is None or value["deserialize"] is None)
            )
        ):
            raise ValueError("Wire field metadata disagrees with its type/annotation evidence")
        return cls(**{**value, "shape": shape, "limits": tuple(value["limits"])})


@dataclass(frozen=True, slots=True)
class JavaDto:
    service: str
    file: str
    line: int
    name: str
    fields: tuple[JavaField, ...]
    limits: tuple[str, ...] = ()
    serializer: SerializerKind = SerializerKind.UNKNOWN
    serializer_evidence: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (
            not isinstance(self.serializer, SerializerKind)
            or not all(isinstance(v, str) and v for v in self.serializer_evidence)
            or not all(isinstance(v, str) and v for v in self.limits)
        ):
            raise ValueError("Invalid DTO serialization evidence")


def verify_serializers(
    root: Path, dtos: tuple[JavaDto, ...], services: tuple[Service, ...]
) -> None:
    """Bind saved model selection to the dependency evidence rather than trusting a label."""
    contexts = {s.name: serializer_context(root, s, services) for s in services}
    for dto in dtos:
        kind, evidence = contexts[dto.service]
        if dto.serializer_evidence != evidence or dto.serializer is not kind:
            raise ValueError("Prepared serializer selection disagrees with its source evidence")


class JavaResponseKind(StrEnum):
    DECLARATION = "declaration"
    CALL = "call"


@dataclass(frozen=True, slots=True)
class JavaResponse:
    file: str
    first: int
    last: int
    type: str
    kind: JavaResponseKind
    column: int = 0


@dataclass(frozen=True, slots=True)
class JavaRequest:
    file: str
    first: int
    last: int
    kind: JavaResponseKind
    type: str | None
    present: bool | None
    media: tuple[str, ...] | None
    column: int = 0


@dataclass(frozen=True, slots=True)
class JavaController:
    service: str
    file: str
    line: int
    name: str
    fields: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class JavaEndpoint:
    service: str
    file: str
    line: int
    paths: tuple[str, ...]
    versioned: bool
    uncertain: bool


@dataclass(frozen=True, slots=True)
class JavaLoopCall:
    service: str
    file: str
    line: int
    name: str
    column: int


@dataclass(frozen=True, slots=True)
class JavaMessage:
    service: str
    file: str
    line: int
    framework: str
    role: str
    names: tuple[str, ...] | None
    limits: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class JavaPayload:
    service: str
    file: str
    line: int
    parameter: str
    type: str
    validated: bool
    json: bool | None


class HttpReceiverKind(StrEnum):
    SUPPORTED = "supported"
    OTHER = "other"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class JavaHttpCall:
    file: str
    line: int
    column: int
    name: str
    receiver: HttpReceiverKind
    arguments: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class JavaAnnotation:
    name: str
    arguments: str
    qualified_name: str = ""
    line: int = 0
    end_line: int = 0


@dataclass(frozen=True, slots=True)
class JavaClientMethod:
    file: str
    first: int
    last: int
    column: int
    name: str
    annotations: tuple[JavaAnnotation, ...]
    parameters: str
    return_type: str


@dataclass(frozen=True, slots=True)
class JavaClient:
    file: str
    line: int
    annotations: tuple[JavaAnnotation, ...]
    methods: tuple[JavaClientMethod, ...]
    qualified_name: str = ""
    inherited: bool = False


@dataclass(frozen=True, slots=True)
class JavaFacts:
    dtos: tuple[JavaDto, ...] = ()
    responses: tuple[JavaResponse, ...] = ()
    coverage: tuple[CoverageIssue, ...] = ()
    controllers: tuple[JavaController, ...] = ()
    endpoints: tuple[JavaEndpoint, ...] = ()
    loops: tuple[JavaLoopCall, ...] = ()
    messages: tuple[JavaMessage, ...] = ()
    payloads: tuple[JavaPayload, ...] = ()
    requests: tuple[JavaRequest, ...] = ()
    http_calls: tuple[JavaHttpCall, ...] = ()
    client_methods: tuple[JavaClientMethod, ...] = ()
    clients: tuple[JavaClient, ...] = ()
    customizations: tuple[CoverageIssue, ...] = ()


async def extract_java(
    target: Path,
    services: tuple[Service, ...],
    inputs: tuple[JavaAnalysisInputs, ...] | None = None,
) -> JavaFacts:
    target = target.resolve()
    cache = CURRENT_EXTRACTION.get()
    if inputs is None and cache is not None and cache.target == target:
        inputs = cache.java_inputs
    inputs = inputs if inputs is not None else source_inputs(target, services)
    identity = tuple(i.fingerprint for i in inputs)
    if cache is not None and cache.target == target:
        async with cache.java_lock:
            if (
                cache.java is None
                or cache.java_services != services
                or cache.java_fingerprint != identity
            ):
                cache.rest = None
                cache.graph = None
                cache.java = None
                cache.java_services = services
                cache.java_inputs = inputs
                cache.java_fingerprint = ()
                verify_inputs(target, inputs, services)
                cache.java = await _extract_java(target, services, inputs)
                cache.java_fingerprint = identity
            else:
                verify_inputs(target, inputs, services)
            return cache.java
    verify_inputs(target, inputs, services)
    return await _extract_java(target, services, inputs)


async def _extract_java(
    target: Path, services: tuple[Service, ...], inputs: tuple[JavaAnalysisInputs, ...]
) -> JavaFacts:
    dtos = []
    responses = []
    requests = []
    http_calls = []
    client_methods = []
    clients = []
    customizations: list[CoverageIssue] = []
    coverage: list[CoverageIssue] = []
    controllers: list[JavaController] = []
    endpoints: list[JavaEndpoint] = []
    loops: list[JavaLoopCall] = []
    messages: list[JavaMessage] = []
    payloads: list[JavaPayload] = []
    for service, analysis_inputs in zip(services, inputs, strict=True):
        directory = (target / service.root).resolve()
        serializer, serializer_evidence = serializer_context(target, service, services)
        validate_dependencies(target, analysis_inputs)
        coverage.extend(dependency_coverage(analysis_inputs))
        # Target JARs are solver inputs, never entries on the analyzer's runtime classpath.
        with tempfile.TemporaryDirectory(prefix="maze-java-inputs-") as temporary:
            boundary = Path(temporary) / "inputs.json"
            boundary.write_text(
                json.dumps(
                    {
                        "source_roots": [str(target / p) for p in analysis_inputs.source_roots],
                        "sources": [str(target / p.path) for p in analysis_inputs.sources],
                        "dependencies": [
                            str(target / p.path) for p in analysis_inputs.dependencies
                        ],
                    }
                )
            )
            data: Any = json.loads(await run_tool("javaparser", str(directory), str(boundary)))
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("dtos"), list)
            or not isinstance(data.get("responses"), list)
        ):
            raise ScanError("JavaParser returned invalid facts")
        if not isinstance(data.get("http_calls"), list):
            raise ScanError("JavaParser returned invalid HTTP receiver facts")
        for row in data["http_calls"]:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("file"), str)
                or type(row.get("line")) is not int
                or row["line"] < 1
                or type(row.get("column")) is not int
                or row["column"] < 1
                or not isinstance(row.get("name"), str)
                or not isinstance(row.get("arguments"), list)
                or not all(isinstance(a, str) for a in row["arguments"])
                or row.get("receiver") not in {kind.value for kind in HttpReceiverKind}
            ):
                raise ScanError("JavaParser returned invalid HTTP receiver provenance")
            file = (directory / row["file"]).resolve()
            if not file.is_relative_to(target) or not file.is_file():
                raise ScanError("JavaParser HTTP receiver file escapes source")
            relative = file.relative_to(target).as_posix()
            if owner(relative, services) == service.name:
                http_calls.append(
                    JavaHttpCall(
                        relative,
                        row["line"],
                        row["column"],
                        row["name"],
                        HttpReceiverKind(row["receiver"]),
                        tuple(row["arguments"]),
                    )
                )

        def annotations(rows: Any) -> tuple[JavaAnnotation, ...]:
            if not isinstance(rows, list) or not all(
                isinstance(a, dict)
                and isinstance(a.get("name"), str)
                and isinstance(a.get("arguments"), str)
                for a in rows
            ):
                raise ScanError("JavaParser returned invalid annotation facts")
            if not all(
                isinstance(a.get("qualified_name"), str)
                and type(a.get("line")) is int
                and a["line"] > 0
                and type(a.get("end_line")) is int
                and a["end_line"] >= a["line"]
                for a in rows
            ):
                raise ScanError("JavaParser returned invalid annotation provenance")
            return tuple(
                JavaAnnotation(
                    a["name"], a["arguments"], a["qualified_name"], a["line"], a["end_line"]
                )
                for a in rows
            )

        for key in ("clients", "coverage", "customizations"):
            if not isinstance(data.get(key), list):
                raise ScanError("JavaParser returned invalid capability facts")
            for row in data[key]:
                if (
                    not isinstance(row, dict)
                    or not isinstance(row.get("file"), str)
                    or type(row.get("line")) is not int
                    or row["line"] < 1
                ):
                    raise ScanError("JavaParser returned invalid capability provenance")
                file = (directory / row["file"]).resolve()
                if not file.is_relative_to(target) or not file.is_file():
                    raise ScanError("JavaParser capability file escapes source")
                relative = file.relative_to(target).as_posix()
                if owner(relative, services) != service.name:
                    continue
                if key != "clients":
                    if not isinstance(row.get("detail"), str):
                        raise ScanError("JavaParser returned invalid capability gap")
                    (coverage if key == "coverage" else customizations).append(
                        CoverageIssue(
                            CoverageReason.UNSUPPORTED_SOURCE, relative, row["line"], row["detail"]
                        )
                    )
                else:
                    if (
                        not isinstance(row.get("qualified_name"), str)
                        or type(row.get("inherited")) is not bool
                    ):
                        raise ScanError("JavaParser returned invalid client identity")
                    methods = []
                    if not isinstance(row.get("methods"), list):
                        raise ScanError("JavaParser returned invalid client methods")
                    for method in row["methods"]:
                        if (
                            not isinstance(method, dict)
                            or type(method.get("first")) is not int
                            or method["first"] < 1
                            or type(method.get("last")) is not int
                            or method["last"] < method["first"]
                            or type(method.get("column")) is not int
                            or method["column"] < 1
                            or not all(
                                isinstance(method.get(k), str)
                                for k in ("name", "parameters", "return_type")
                            )
                        ):
                            raise ScanError("JavaParser returned invalid client method identity")
                        methods.append(
                            JavaClientMethod(
                                relative,
                                method["first"],
                                method["last"],
                                method["column"],
                                method["name"],
                                annotations(method.get("annotations")),
                                method["parameters"],
                                method["return_type"],
                            )
                        )
                    client_methods.extend(methods)
                    clients.append(
                        JavaClient(
                            relative,
                            row["line"],
                            annotations(row.get("annotations")),
                            tuple(methods),
                            row["qualified_name"],
                            row["inherited"],
                        )
                    )
        for key in ("controllers", "endpoints", "loops", "payloads"):
            if not isinstance(data.get(key), list):
                raise ScanError("JavaParser returned invalid structural facts")
            for row in data[key]:
                if (
                    not isinstance(row, dict)
                    or not isinstance(row.get("file"), str)
                    or type(row.get("line")) is not int
                    or row["line"] < 1
                ):
                    raise ScanError("JavaParser returned invalid structural provenance")
                file = (directory / row["file"]).resolve()
                if not file.is_relative_to(target) or not file.is_file():
                    raise ScanError("JavaParser structural file escapes source")
                relative = file.relative_to(target).as_posix()
                if owner(relative, services) != service.name:
                    continue
                if key == "controllers":
                    if (
                        not isinstance(row.get("fields"), list)
                        or not all(isinstance(f, str) for f in row["fields"])
                        or not isinstance(row.get("name"), str)
                    ):
                        raise ScanError("JavaParser returned invalid controller")
                    controllers.append(
                        JavaController(
                            service.name, relative, row["line"], row["name"], tuple(row["fields"])
                        )
                    )
                elif key == "endpoints":
                    if (
                        not isinstance(row.get("paths"), list)
                        or not all(isinstance(p, str) for p in row["paths"])
                        or type(row.get("versioned")) is not bool
                        or type(row.get("uncertain")) is not bool
                    ):
                        raise ScanError("JavaParser returned invalid endpoint")
                    endpoints.append(
                        JavaEndpoint(
                            service.name,
                            relative,
                            row["line"],
                            tuple(row["paths"]),
                            row["versioned"],
                            row["uncertain"],
                        )
                    )
                elif key == "loops":
                    if (
                        not isinstance(row.get("name"), str)
                        or type(row.get("column")) is not int
                        or row["column"] < 1
                    ):
                        raise ScanError("JavaParser returned invalid loop call")
                    loops.append(
                        JavaLoopCall(
                            service.name, relative, row["line"], row["name"], row["column"]
                        )
                    )
                else:
                    if (
                        not isinstance(row.get("parameter"), str)
                        or not isinstance(row.get("type"), str)
                        or type(row.get("validated")) is not bool
                        or "json" not in row
                        or row["json"] is not None
                        and type(row["json"]) is not bool
                    ):
                        raise ScanError("JavaParser returned invalid payload facts")
                    payloads.append(
                        JavaPayload(
                            service.name,
                            relative,
                            row["line"],
                            row["parameter"],
                            row["type"],
                            row["validated"],
                            row["json"],
                        )
                    )
        if not isinstance(data.get("messages"), list):
            raise ScanError("JavaParser returned invalid messaging facts")
        for row in data["messages"]:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("file"), str)
                or type(row.get("line")) is not int
                or row["line"] < 1
                or row.get("framework") not in {"spring", "quarkus", "unsupported", "spring-custom"}
                or row.get("role") not in {"producer", "consumer"}
                or "names" not in row
                or not isinstance(row.get("limits"), list)
                or not all(isinstance(limit, str) for limit in row["limits"])
                or not (
                    row.get("names") is None
                    or isinstance(row["names"], list)
                    and all(isinstance(name, str) for name in row["names"])
                )
            ):
                raise ScanError("JavaParser returned malformed messaging provenance")
            file = (directory / row["file"]).resolve()
            if not file.is_relative_to(target) or not file.is_file():
                raise ScanError("JavaParser messaging file escapes source")
            relative = file.relative_to(target).as_posix()
            if owner(relative, services) == service.name:
                messages.append(
                    JavaMessage(
                        service.name,
                        relative,
                        row["line"],
                        row["framework"],
                        row["role"],
                        tuple(row["names"]) if row["names"] is not None else None,
                        tuple(row["limits"]),
                    )
                )
        if not isinstance(data.get("requests"), list):
            raise ScanError("JavaParser returned invalid request facts")
        for row in data["requests"]:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("file"), str)
                or row.get("kind") not in {"declaration", "call"}
                or type(row.get("first")) is not int
                or type(row.get("last")) is not int
                or row["first"] < 1
                or row["last"] < row["first"]
                or type(row.get("column")) is not int
                or row["column"] < 1
                or row.get("present") is not None
                and type(row["present"]) is not bool
                or row.get("type") is not None
                and not isinstance(row["type"], str)
                or row.get("media") is not None
                and (
                    not isinstance(row["media"], list)
                    or not all(isinstance(m, str) for m in row["media"])
                )
            ):
                raise ScanError("JavaParser returned invalid request provenance")
            file = (directory / row["file"]).resolve()
            if not file.is_relative_to(target) or not file.is_file():
                raise ScanError("JavaParser request file escapes source")
            relative = file.relative_to(target).as_posix()
            if owner(relative, services) == service.name:
                requests.append(
                    JavaRequest(
                        relative,
                        row["first"],
                        row["last"],
                        JavaResponseKind(row["kind"]),
                        row["type"],
                        row["present"],
                        tuple(row["media"]) if row["media"] is not None else None,
                        row["column"],
                    )
                )
        for row in data["responses"]:
            if not isinstance(row, dict) or row.get("kind") not in {"declaration", "call"}:
                raise ScanError("JavaParser returned invalid response provenance")
            file = (directory / row["file"]).resolve()
            if not file.is_relative_to(target) or not file.is_file():
                raise ScanError("JavaParser response file escapes source")
            relative = file.relative_to(target).as_posix()
            if owner(relative, services) == service.name:
                if (
                    type(row["first"]) is not int
                    or type(row["last"]) is not int
                    or row["first"] < 1
                    or row["last"] < row["first"]
                    or type(row.get("column")) is not int
                    or row["column"] < 1
                ):
                    raise ScanError("Invalid JavaParser response location")
                responses.append(
                    JavaResponse(
                        relative,
                        row["first"],
                        row["last"],
                        str(row["type"]),
                        JavaResponseKind(row["kind"]),
                        row["column"],
                    )
                )
        for row in data["dtos"]:
            if not isinstance(row, dict) or not isinstance(row.get("file"), str):
                raise ScanError("JavaParser returned malformed file provenance")
            file = (directory / row["file"]).resolve()
            if not file.is_relative_to(target) or not file.is_file():
                raise ScanError("JavaParser file escapes target source")
            relative = file.relative_to(target).as_posix()
            if owner(relative, services) != service.name:
                continue
            line = row.get("line")
            if not isinstance(line, int) or line < 1:
                raise ScanError("JavaParser returned invalid source line")
            if "problem" in row:
                coverage.append(
                    CoverageIssue(CoverageReason.UNSUPPORTED, relative, line, str(row["problem"]))
                )
                continue
            try:
                fields = tuple(JavaField.parse(f) for f in row["fields"])
            except (ValueError, TypeError, KeyError) as exc:
                raise ScanError("JavaParser returned malformed wire fields") from exc
            if len({f.name for f in fields}) != len(fields) or any(f.line < 1 for f in fields):
                raise ScanError("JavaParser returned invalid DTO fields")
            dtos.append(
                JavaDto(
                    service.name,
                    relative,
                    line,
                    str(row["name"]),
                    fields,
                    tuple(row["limits"]),
                    serializer,
                    serializer_evidence,
                )
            )
    verify_inputs(target, inputs, services)
    return JavaFacts(
        tuple(dtos),
        tuple(responses),
        tuple(coverage),
        tuple(controllers),
        tuple(endpoints),
        tuple(loops),
        tuple(messages),
        tuple(payloads),
        tuple(requests),
        tuple(http_calls),
        tuple(client_methods),
        tuple(clients),
        tuple(customizations),
    )
