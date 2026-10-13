"""Offline protobuf descriptor snapshots and compatibility via the pinned Buf CLI."""

import json
import tempfile
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
from typing import Any

from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.diagnostics import buf_message
from orchestrator.core.discovery.services import IGNORED, Service, discover_services, owner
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
        if any(part in IGNORED or part.startswith(".") for part in relative.parts):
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
    left: ProtoImage, right: ProtoImage, identity: str, *, severity: Severity
) -> tuple[Violation, ...]:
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
                    issue=f"gRPC schema mismatch: {buf_message(row['message'])}",
                    details=(
                        f"RPC service: {identity}",
                        f"Schema comparison: {right.service} against reference {left.service}",
                        "Replica comparison; client/server roles are unresolved."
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
                        title="gRPC contract disagreement"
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
                                "replica; client/server roles unresolved"
                                if severity is Severity.WARNING
                                else "baseline → current",
                            ),
                        ),
                    ),
                )
            )
        return tuple(findings)


async def compare_buf(
    facts: BufFacts,
) -> tuple[tuple[Violation, ...], tuple[CoverageIssue, ...], int]:
    findings: list[Violation] = []
    coverage = list(facts.coverage)
    compared = 0
    by_identity: dict[str, list[ProtoImage]] = {}
    for image in facts.images:
        for identity in image.rpc_services:
            by_identity.setdefault(identity, []).append(image)
    for identity, images in sorted(by_identity.items()):
        for left, right in combinations(images, 2):
            if left.service == right.service:
                continue
            compared += 1
            findings.extend(await _compare(left, right, identity, severity=Severity.WARNING))
            findings.extend(await _compare(right, left, identity, severity=Severity.WARNING))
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
