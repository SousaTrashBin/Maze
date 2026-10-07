"""JavaParser DTO facts, scoped per service and immutable across analysis jobs."""

import json
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from orchestrator.core.cache import CURRENT_EXTRACTION
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.scanner import ScanError
from orchestrator.core.services import Service, owner
from orchestrator.core.toolchain import run_tool


@dataclass(frozen=True, slots=True)
class JavaField:
    name: str
    type: str
    line: int


@dataclass(frozen=True, slots=True)
class JavaDto:
    service: str
    file: str
    line: int
    name: str
    fields: tuple[JavaField, ...]
    limits: tuple[str, ...] = ()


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


@dataclass(frozen=True, slots=True)
class JavaRequest:
    file: str
    first: int
    last: int
    kind: JavaResponseKind
    type: str | None
    present: bool | None
    media: tuple[str, ...] | None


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


async def extract_java(target: Path, services: tuple[Service, ...]) -> JavaFacts:
    target = target.resolve()
    cache = CURRENT_EXTRACTION.get()
    if cache is not None and cache.target == target:
        async with cache.java_lock:
            if cache.java is None or cache.java_services != services:
                cache.java = await _extract_java(target, services)
                cache.java_services = services
            return cache.java
    return await _extract_java(target, services)


async def _extract_java(target: Path, services: tuple[Service, ...]) -> JavaFacts:
    dtos = []
    responses = []
    requests = []
    coverage = []
    controllers: list[JavaController] = []
    endpoints: list[JavaEndpoint] = []
    loops: list[JavaLoopCall] = []
    messages: list[JavaMessage] = []
    payloads: list[JavaPayload] = []
    for service in services:
        directory = (target / service.root).resolve()
        data: Any = json.loads(await run_tool("javaparser", str(directory)))
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("dtos"), list)
            or not isinstance(data.get("responses"), list)
        ):
            raise ScanError("JavaParser returned invalid facts")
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
                    if not isinstance(row.get("name"), str):
                        raise ScanError("JavaParser returned invalid loop call")
                    loops.append(JavaLoopCall(service.name, relative, row["line"], row["name"]))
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
                ):
                    raise ScanError("Invalid JavaParser response location")
                responses.append(
                    JavaResponse(
                        relative,
                        row["first"],
                        row["last"],
                        str(row["type"]),
                        JavaResponseKind(row["kind"]),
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
            fields = tuple(
                JavaField(str(f["name"]), str(f["type"]), int(f["line"])) for f in row["fields"]
            )
            if len({f.name for f in fields}) != len(fields) or any(f.line < 1 for f in fields):
                raise ScanError("JavaParser returned invalid DTO fields")
            dtos.append(
                JavaDto(
                    service.name, relative, line, str(row["name"]), fields, tuple(row["limits"])
                )
            )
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
    )
