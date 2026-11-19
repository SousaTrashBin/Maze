"""Offline protobuf descriptor snapshots and compatibility via the pinned Buf CLI."""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass, replace
from itertools import combinations
from pathlib import Path
from typing import Any

from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.diagnostics import buf_message
from orchestrator.core.discovery.services import Service, discover_services, ignored, owner
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import Severity, Violation
from orchestrator.core.rules import RuleId, external_rule_id
from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.toolchain import run_tool

BUF_CONFIG = '{"version":"v2","breaking":{"use":["WIRE_JSON"]}}'


@dataclass(frozen=True, slots=True)
class ProtoImage:
    service: str
    document: str
    rpc_services: tuple[str, ...]
    files: tuple[str, ...]
    source_names: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class BufFacts:
    images: tuple[ProtoImage, ...] = ()
    baseline_images: tuple[ProtoImage, ...] = ()
    coverage: tuple[CoverageIssue, ...] = ()
    source_bindings: tuple[RpcSourceBinding, ...] = ()


@dataclass(frozen=True, slots=True)
class RpcRequiredMethod:
    name: str
    file: str
    line: int
    column: int


@dataclass(frozen=True, slots=True)
class RpcSourceBinding:
    consumer: str
    provider: str
    rpc_service: str
    required: tuple[RpcRequiredMethod, ...]
    provider_file: str
    provider_line: int


@dataclass(frozen=True, slots=True)
class RpcMethod:
    rpc_service: str
    name: str
    file: str

    @property
    def identity(self) -> str:
        return f"{self.rpc_service}/{self.name}"


def _rpc_methods(image: ProtoImage, identity: str | None = None) -> tuple[RpcMethod, ...]:
    """Validate descriptor identities before comparing operation availability."""
    try:
        document: Any = json.loads(image.document)
    except (ValueError, TypeError) as exc:
        raise ScanError("Invalid RPC method descriptor document") from exc
    if not isinstance(document, dict) or not isinstance(document.get("file"), list):
        raise ScanError("Invalid RPC method descriptor files")
    if (
        not image.files
        or len(image.source_names) != len(image.files)
        or len(set(image.source_names)) != len(image.source_names)
        or any(
            not isinstance(path, str)
            or not path
            or Path(path).is_absolute()
            or ".." in Path(path).parts
            for path in (*image.files, *image.source_names)
        )
    ):
        raise ScanError("Invalid RPC method source mapping")
    locations = dict(zip(image.source_names, image.files, strict=True))
    methods: list[RpcMethod] = []
    files: set[str] = set()
    services: set[str] = set()
    for file in document["file"]:
        if not isinstance(file, dict) or not isinstance(file.get("name"), str):
            raise ScanError("Invalid RPC method descriptor file")
        name = file["name"]
        if not name or name in files or Path(name).is_absolute() or ".." in Path(name).parts:
            raise ScanError("Invalid or duplicate RPC descriptor path")
        files.add(name)
        package, rows = file.get("package", ""), file.get("service", [])
        if not isinstance(package, str) or not isinstance(rows, list):
            raise ScanError("Invalid RPC service inventory")
        for service in rows:
            if (
                not isinstance(service, dict)
                or not isinstance(service.get("name"), str)
                or not service["name"]
            ):
                raise ScanError("Invalid RPC service name")
            qualified = ".".join(filter(None, (package, service["name"])))
            if qualified in services:
                raise ScanError("Duplicate RPC service identity")
            services.add(qualified)
            inventory = service.get("method", [])
            if not isinstance(inventory, list):
                raise ScanError("Invalid RPC method inventory")
            seen: set[str] = set()
            for method in inventory:
                if (
                    not isinstance(method, dict)
                    or not isinstance(method.get("name"), str)
                    or not method["name"]
                    or method["name"] in seen
                ):
                    raise ScanError("Invalid or duplicate RPC method identity")
                seen.add(method["name"])
                if identity is None or qualified == identity:
                    if name not in locations:
                        raise ScanError("RPC method lacks owned source mapping")
                    methods.append(RpcMethod(qualified, method["name"], locations[name]))
    if (
        tuple(sorted(services)) != image.rpc_services
        or identity is not None
        and identity not in services
        or not set(locations).issubset(files)
    ):
        raise ScanError("RPC method inventory disagrees with service/source identities")
    return tuple(sorted(methods, key=lambda method: method.identity))


def _method_removals(
    left: ProtoImage, right: ProtoImage, identity: str, *, severity: Severity
) -> tuple[Violation, ...]:
    retained = {method.name for method in _rpc_methods(right, identity)}
    findings = []
    for method in _rpc_methods(left, identity):
        if method.name in retained:
            continue
        findings.append(
            Violation(
                severity=severity,
                file=_rpc_service_file(right, identity),
                line_number=0,
                line_content=method.identity,
                rule_id=RuleId.GRPC_METHOD,
                issue=(
                    "gRPC replica contract disagreement; client/server roles unresolved: "
                    if severity is Severity.WARNING
                    else ""
                )
                + f"RPC method {method.identity} is absent from {right.service}'s compared contract.",
                details=(
                    f"Reference contract: {left.service}; declaration: {method.file}",
                    f"Compared contracts: {', '.join(right.files)}",
                    "Operation availability comparison; not a WIRE_JSON encoding finding.",
                    "Client/server roles and actual invocation remain unresolved."
                    if severity is Severity.WARNING
                    else "Baseline method retention policy; deployed consumer use and invocation are not established.",
                ),
                presentation=FindingPresentation(
                    identity=(
                        "replica" if severity is Severity.WARNING else "baseline",
                        left.service,
                        right.service,
                        method.identity,
                    ),
                    title="gRPC replica contract disagreement (client/server roles unresolved)"
                    if severity is Severity.WARNING
                    else "gRPC method missing from compared contract",
                    category="RPC method availability",
                    entities=(
                        ReportEntity("Reference service", left.service),
                        ReportEntity("Compared service", right.service),
                        *(
                            (ReportEntity("RPC service", method.rpc_service),)
                            if severity is Severity.WARNING
                            else ()
                        ),
                        ReportEntity("RPC method", method.identity),
                        ReportEntity("Reference declaration", method.file),
                        ReportEntity(
                            "Comparison",
                            "replica; client/server roles unresolved"
                            if severity is Severity.WARNING
                            else "baseline → current",
                        ),
                        ReportEntity("Compared contracts", ", ".join(right.files)),
                    ),
                ),
            )
        )
    return tuple(findings)


def _rpc_service_file(image: ProtoImage, identity: str) -> str:
    """Locate the retained service, including a valid service with no methods."""
    locations = dict(zip(image.source_names, image.files, strict=True))
    document: Any = json.loads(image.document)
    for file in document["file"]:
        for service in file.get("service", []):
            qualified = ".".join(filter(None, (file.get("package", ""), service["name"])))
            if qualified == identity:
                return locations.get(file["name"], f"{image.service} protobuf module")
    raise ScanError("Compared RPC service is absent from descriptor inventory")


async def _validate_image(image: ProtoImage) -> None:
    """Let pinned Buf validate all descriptor fields, even without a comparison."""
    _rpc_methods(image)
    with tempfile.TemporaryDirectory(prefix="maze-buf-validation-") as directory:
        root = Path(directory)
        descriptor = root / "image.json"
        descriptor.write_text(image.document)
        await run_tool(
            "buf",
            "build",
            str(descriptor),
            "--as-file-descriptor-set",
            "--output",
            str(root / "validated.binpb"),
        )


def proto_source_path(relative: Path) -> Path:
    for prefix in ("src/main/proto", "src/main/protobuf", "proto", "protos"):
        if relative.is_relative_to(prefix):
            return relative.relative_to(prefix)
    return relative


async def extract_buf(target: Path, inventory: tuple[Service, ...] | None = None) -> BufFacts:
    target = target.resolve()
    inventory = discover_services(target) if inventory is None else inventory
    sources: dict[str, list[Path]] = {service.name: [] for service in inventory}
    coverage = []
    for path in sorted(target.rglob("*.proto")):
        relative = path.relative_to(target)
        if ignored(relative.parts):
            continue
        service_name = owner(relative.as_posix(), inventory)
        if service_name is None:
            coverage.append(
                CoverageIssue(
                    CoverageReason.AMBIGUOUS_SERVICE,
                    relative.as_posix(),
                    1,
                    "Protobuf file has no discovered service owner.",
                )
            )
        else:
            sources[service_name].append(path)
    images = []
    for service in inventory:
        paths = sources[service.name]
        if not paths:
            continue
        with tempfile.TemporaryDirectory(prefix="maze-buf-") as directory:
            temporary = Path(directory)
            source = temporary / "source"
            source.mkdir()
            names: set[str] = set()
            source_names = []
            for path in paths:
                relative = proto_source_path(path.relative_to(target / service.root))
                if relative.as_posix() in names:
                    raise ScanError("Ambiguous protobuf import paths in one service")
                names.add(relative.as_posix())
                source_names.append(relative.as_posix())
                destination = source / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(path.read_bytes())
            # Copy only schema files, ignoring target buf configs, plugins, registries and build hooks.
            output = temporary / "image.json"
            await run_tool(
                "buf",
                "build",
                str(source),
                "--config",
                BUF_CONFIG,
                "--disable-symlinks",
                "--as-file-descriptor-set",
                "--output",
                str(output),
            )
            data: Any = json.loads(output.read_text())
            if not isinstance(data, dict) or not isinstance(data.get("file"), list):
                raise ScanError("Buf returned invalid descriptor facts")
            rpc_services = tuple(
                sorted(
                    ".".join(filter(None, (file.get("package", ""), rpc["name"])))
                    for file in data["file"]
                    for rpc in file.get("service", [])
                )
            )
            images.append(
                ProtoImage(
                    service.name,
                    json.dumps(data, sort_keys=True, separators=(",", ":")),
                    rpc_services,
                    tuple(path.relative_to(target).as_posix() for path in paths),
                    tuple(source_names),
                )
            )
    return BufFacts(tuple(images), coverage=tuple(coverage))


async def _compare(
    left: ProtoImage,
    right: ProtoImage,
    identity: str,
    *,
    severity: Severity,
    source_bound: bool = False,
) -> tuple[Violation, ...]:
    availability = (
        () if source_bound else _method_removals(left, right, identity, severity=severity)
    )
    with tempfile.TemporaryDirectory(prefix="maze-buf-diff-") as directory:
        root = Path(directory)
        base = root / "base.json"
        revision = root / "revision.json"
        base.write_text(left.document)
        revision.write_text(right.document)
        # Buf selects only this RPC service and its transitive payloads/imports.
        for input_file, output_file in (
            (base, root / "base.binpb"),
            (revision, root / "revision.binpb"),
        ):
            await run_tool(
                "buf",
                "build",
                str(input_file),
                "--type",
                identity,
                "--as-file-descriptor-set",
                "--output",
                str(output_file),
            )
        role_note = (
            "; source roles qualified for operation availability only"
            if source_bound
            else "; client/server roles unresolved"
        )
        raw = await run_tool(
            "buf",
            "breaking",
            str(root / "revision.binpb"),
            "--against",
            str(root / "base.binpb"),
            "--config",
            BUF_CONFIG,
            "--error-format",
            "json",
            accepted=(0, 100),
        )
        rows: list[Any] = [json.loads(line) for line in raw.splitlines() if line.strip()]
        findings: list[Violation] = []
        for row in rows:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("type"), str)
                or not isinstance(row.get("message"), str)
            ):
                raise ScanError("Buf returned malformed compatibility diagnostics")
            locations = dict(zip(right.source_names, right.files, strict=True))
            location = locations.get(row.get("path", ""), f"{right.service} protobuf module")
            line = row.get("start_line", 0)
            if type(line) is not int or line < 0:
                raise ScanError("Buf returned malformed source coordinates")
            if row.get("path", "") not in locations:
                line = 0
            findings.append(
                Violation(
                    severity=severity,
                    file=location,
                    line_number=line,
                    line_content="",
                    issue=(
                        f"gRPC replica contract disagreement{role_note}: "
                        if severity is Severity.WARNING
                        else "gRPC schema mismatch: "
                    )
                    + buf_message(row["message"]),
                    details=(
                        f"RPC service: {identity}",
                        f"Schema comparison: {right.service} against reference {left.service}",
                        f"Replica comparison{role_note}."
                        if severity is Severity.WARNING
                        else "Baseline comparison; the declared compatibility policy is violated.",
                    ),
                    rule_id=external_rule_id("buf", row["type"]),
                    tool_message=row["message"],
                    presentation=FindingPresentation(
                        identity=(
                            "replica" if severity is Severity.WARNING else "baseline",
                            left.service,
                            right.service,
                            identity,
                            *left.files,
                            location,
                            "against",
                            *right.files,
                        )
                        if not row["type"].startswith("RPC_")
                        else None,
                        # Buf's structured row identifies a service/file, but not
                        # an RPC method. Keep operation rules as singletons rather
                        # than parsing prose and conflating different methods.
                        title=f"gRPC replica contract disagreement{role_note}"
                        if severity is Severity.WARNING
                        else "gRPC contract disagreement"
                        if not row["type"].startswith("RPC_")
                        else "gRPC operation disagreement (operation identity unavailable)",
                        category=row["type"],
                        entities=(
                            ReportEntity("Reference service", left.service),
                            ReportEntity("Compared service", right.service),
                            ReportEntity("Reference contracts", ", ".join(left.files), left.files),
                            ReportEntity("Compared contracts", ", ".join(right.files), right.files),
                            ReportEntity("RPC service", identity),
                            ReportEntity("Diagnostic location", location),
                            ReportEntity(
                                "Comparison",
                                f"replica{role_note}"
                                if severity is Severity.WARNING
                                else "baseline → current",
                            ),
                        ),
                    ),
                )
            )
        return (*availability, *findings)


def _required_method_missing(
    binding: RpcSourceBinding,
    method: RpcRequiredMethod,
    provider: ProtoImage,
) -> Violation:
    identity = f"{binding.rpc_service}/{method.name}"
    return Violation(
        severity=Severity.WARNING,
        file=method.file,
        line_number=method.line,
        line_content=identity,
        rule_id=RuleId.GRPC_METHOD,
        issue=f"Source-bound gRPC call requires {identity}, absent from {binding.provider}'s declared contract.",
        details=(
            f"Direct client call: {method.file}:{method.line}:{method.column}",
            f"Provider declaration: {binding.provider_file}:{binding.provider_line}",
            f"Compared contracts: {', '.join(provider.files)}",
            "Source declarations and selected configuration establish this binding; runtime availability and invocation are unverified.",
            "Operation availability comparison; not a WIRE_JSON encoding finding.",
        ),
        presentation=FindingPresentation(
            identity=("source-bound", binding.consumer, binding.provider, identity),
            title="Source-called gRPC method missing from provider contract",
            category="RPC method availability",
            entities=(
                ReportEntity("Consumer", binding.consumer),
                ReportEntity("Producer", binding.provider),
                ReportEntity("RPC method", identity),
                ReportEntity("RPC service", binding.rpc_service),
                ReportEntity("Client call", f"{method.file}:{method.line}:{method.column}"),
                ReportEntity(
                    "Provider declaration", f"{binding.provider_file}:{binding.provider_line}"
                ),
                ReportEntity("Comparison", "source-bound client → provider"),
            ),
        ),
    )


def _replica_severity(finding: Violation) -> Violation:
    """Keep only wire conflicts as replica warnings.

    With client/server roles unresolved, a copy that lacks an RPC, a field or a reservation, or
    names a field differently, still decodes the other copy's binary messages; those are evolution
    or JSON-name rules, so they stay visible as information.
    """
    category = finding.presentation.category if finding.presentation else ""
    informational = (
        category == "RPC method availability"
        or "NO_DELETE" in category
        or "RESERVED" in category
        or category.endswith(("_SAME_NAME", "_SAME_JSON_NAME"))
    )
    return replace(finding, severity=Severity.INFO) if informational else finding


async def compare_buf(
    facts: BufFacts,
) -> tuple[tuple[Violation, ...], tuple[CoverageIssue, ...], int]:
    for image in (*facts.images, *facts.baseline_images):
        await _validate_image(image)
    findings: list[Violation] = []
    coverage = list(facts.coverage)
    compared = 0
    by_identity: dict[str, list[ProtoImage]] = {}
    for image in facts.images:
        for identity in image.rpc_services:
            by_identity.setdefault(identity, []).append(image)
    replica_seen: set[tuple[str, int, str, str]] = set()
    for identity, images in sorted(by_identity.items()):
        for left, right in combinations(images, 2):
            if left.service == right.service:
                continue
            compared += 1
            bindings = [
                binding
                for binding in facts.source_bindings
                if binding.rpc_service == identity
                and {binding.consumer, binding.provider} == {left.service, right.service}
            ]
            bound = len({(b.consumer, b.provider) for b in bindings}) == 1
            if bound:
                for binding in bindings:
                    provider = left if binding.provider == left.service else right
                    retained = {method.name for method in _rpc_methods(provider, identity)}
                    for method in binding.required:
                        if method.name not in retained:
                            findings.append(_required_method_missing(binding, method, provider))
            for reference, compared_image in ((left, right), (right, left)):
                for finding in await _compare(
                    reference,
                    compared_image,
                    identity,
                    severity=Severity.WARNING,
                    source_bound=bound,
                ):
                    # Identical copies compared against one service repeat the same diagnostic.
                    key = (finding.file, finding.line_number, finding.issue, finding.line_content)
                    if key not in replica_seen:
                        replica_seen.add(key)
                        findings.append(_replica_severity(finding))
    current = {image.service: image for image in facts.images}
    for previous in facts.baseline_images:
        revision = current.get(previous.service)
        for identity in previous.rpc_services:
            if revision is None or identity not in revision.rpc_services:
                findings.append(
                    Violation(
                        severity=Severity.ERROR,
                        file=revision.files[0] if revision else previous.files[0],
                        line_number=0,
                        line_content=identity,
                        rule_id=RuleId.GRPC_SERVICE,
                        issue=f"Buf RPC service removed from {previous.service}: {identity}.",
                        presentation=FindingPresentation(
                            identity=("baseline", previous.service, identity, *previous.files),
                            title="gRPC RPC service removed",
                            category="RPC service removal",
                            entities=(
                                ReportEntity("Service", previous.service),
                                ReportEntity("RPC service", identity),
                                ReportEntity("Baseline contracts", ", ".join(previous.files)),
                                ReportEntity(
                                    "Current contracts",
                                    ", ".join(revision.files) if revision else "none",
                                ),
                                ReportEntity("Comparison", "baseline → current"),
                            ),
                        ),
                    )
                )
                compared += 1
                continue
            findings.extend(await _compare(previous, revision, identity, severity=Severity.ERROR))
            compared += 1
    if facts.images and not compared:
        coverage.append(
            CoverageIssue(
                CoverageReason.MISSING_CONTRACT,
                ".",
                1,
                "No replicated RPC service or matching baseline RPC contract to compare.",
            )
        )
    return tuple(dict.fromkeys(findings)), tuple(coverage), compared
