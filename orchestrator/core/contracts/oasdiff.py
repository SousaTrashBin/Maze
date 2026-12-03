"""Local-only OpenAPI comparison through the pinned oasdiff executable."""

import json
import tempfile
from pathlib import Path
from typing import Any

from orchestrator.core.communication.http import RestOperation
from orchestrator.core.contracts.operation_consumers import operation_consumers
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import Severity, Violation
from orchestrator.core.rules import external_rule_id
from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.toolchain import run_tool


def require_internal_refs(value: Any) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if key in {"$ref", "$dynamicRef"} and (
                not isinstance(child, str) or not child.startswith("#")
            ):
                raise ValueError(
                    "External contract references are not resolved; supply a locally bundled OpenAPI document"
                )
            require_internal_refs(child)
    elif isinstance(value, list):
        for child in value:
            require_internal_refs(child)


async def compare_openapi(
    baseline: dict[str, dict[str, Any]],
    current: dict[str, dict[str, Any]],
    *,
    baseline_paths: dict[str, tuple[str, ...]] | None = None,
    current_paths: dict[str, tuple[str, ...]] | None = None,
    consumer_operations: tuple[RestOperation, ...] = (),
) -> tuple[Violation, ...]:
    findings = []
    with tempfile.TemporaryDirectory(prefix="maze-oasdiff-") as directory:
        config = Path(directory) / "config.yaml"
        config.write_text("{}\n")
        for index, (service, previous) in enumerate(sorted(baseline.items())):
            # A removed service is compared with an empty contract; info is often left out.
            info = previous.get("info", {"title": service, "version": "0"})
            revision = current.get(
                service, {"openapi": previous["openapi"], "info": info, "paths": {}}
            )
            require_internal_refs(previous)
            require_internal_refs(revision)
            base = Path(directory) / f"{index}-base.json"
            candidate = Path(directory) / f"{index}-revision.json"
            base.write_text(json.dumps(previous))
            candidate.write_text(json.dumps(revision))
            # Without --fail-on, a finding is JSON output, not a scanner failure.
            output = await run_tool(
                "oasdiff",
                "breaking",
                "--config",
                str(config),
                "--allow-external-refs=false",
                "--format",
                "json",
                str(base),
                str(candidate),
            )
            data: Any = json.loads(output)
            if data is None:
                data = []
            if not isinstance(data, list):
                raise ScanError("oasdiff returned an invalid finding list")
            for row in data:
                if (
                    not isinstance(row, dict)
                    or not isinstance(row.get("id"), str)
                    or not isinstance(row.get("text"), str)
                    or row.get("level") not in {1, 2, 3}
                ):
                    raise ScanError("oasdiff returned malformed findings")
                location = f"{row.get('operation', '')} {row.get('path', '')}".strip()
                matches = (
                    operation_consumers(
                        service,
                        row["operation"],
                        row["path"],
                        consumer_operations,
                        document=previous,
                        current_document=revision,
                    )
                    if isinstance(row.get("operation"), str) and isinstance(row.get("path"), str)
                    else ()
                )
                findings.append(
                    Violation(
                        severity={1: Severity.INFO, 2: Severity.WARNING, 3: Severity.ERROR}[
                            row["level"]
                        ],
                        file=f"{service} OpenAPI Spec",
                        line_number=0,
                        line_content=location,
                        issue=f"OpenAPI compatibility: {row['text']}",
                        rule_id=external_rule_id("oasdiff", row["id"]),
                        tool_message=row["text"],
                        presentation=FindingPresentation(
                            identity=(
                                service,
                                "baseline → current",
                                row.get("operation", ""),
                                row.get("path", ""),
                            ),
                            title="OpenAPI evolution disagreement",
                            category=row["id"],
                            entities=(
                                ReportEntity("Service", service),
                                ReportEntity("Operation", location or "document"),
                                ReportEntity("Comparison", "baseline → current"),
                                ReportEntity(
                                    "Baseline contracts",
                                    ", ".join((baseline_paths or {}).get(service, ()))
                                    or "path unavailable",
                                ),
                                ReportEntity(
                                    "Current contracts",
                                    ", ".join((current_paths or {}).get(service, ()))
                                    or ("path unavailable" if service in current else "none"),
                                ),
                                ReportEntity(
                                    "Known source-bound consumers",
                                    "Supported local operation matches; actual invocation and field use are unknown."
                                    if matches
                                    else "No uniquely supported local operation match; consumer impact remains unknown.",
                                    tuple(match.describe() for match in matches),
                                ),
                            ),
                        )
                        if all(isinstance(row.get(key, ""), str) for key in ("operation", "path"))
                        else None,
                    )
                )
    return tuple(findings)
