"""Semgrep process adapter. Raw JSON is decoded into typed findings here."""

import asyncio
import json
import shutil
from collections.abc import Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import yaml

from orchestrator.core.analysis.base_validator import TargetPath
from orchestrator.core.analysis.cache import ExtractionCache
from orchestrator.core.capture import layout_parts
from orchestrator.core.presentation import FindingPresentation
from orchestrator.core.results import Severity, Violation
from orchestrator.core.rules import RuleId, external_rule_id
from orchestrator.core.source import read_source_line, source_excerpt
from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.execution import analyzer_slot, positive_environment
from orchestrator.core.tooling.process import capture

SCAN_TIMEOUT_SECONDS = 180
SCAN_EXCLUSIONS = (
    "**/.maze-preparation/**",
    "**/.github/**",
    "**/.git/**",
    "**/node_modules/**",
    "**/.venv/**",
)
# Semgrep globs match at any depth, so test and build-output folders are dropped after the scan
# with the layout rule; a production package named test or build stays analyzed.
EXCLUDED_LAYOUT = frozenset({"test", "tests", "target", "build"})


@dataclass(frozen=True, slots=True, kw_only=True)
class SemgrepFinding:
    path: Path
    line: int
    message: str
    severity: Severity
    check_id: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "path", self.path.resolve())

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> "SemgrepFinding":
        """Convert the external tool's schema at the process boundary."""
        path = Path(data["path"]).resolve()
        line = data["start"]["line"]
        if not isinstance(line, int) or line < 1:
            raise ValueError("Finding line must be a positive integer")
        return cls(
            path=path,
            line=line,
            message=str(data["extra"]["message"]),
            severity=Severity(data["extra"]["severity"]),
            check_id=str(data["check_id"]),
        )

    def to_violation(self, *, relative_to: TargetPath | None = None) -> Violation:
        file = (
            self.path.relative_to(Path(relative_to).resolve())
            if relative_to is not None
            else self.path
        )
        return Violation(
            severity=self.severity,
            file=str(file),
            line_number=self.line,
            line_content=read_source_line(self.path, self.line),
            issue=self.message,
            rule_id=(
                RuleId.HARDCODED_ENDPOINT
                if self.check_id.rsplit(".", 1)[-1]
                in {"hardcoded-ip-or-localhost-java", "hardcoded-ip-python", "hardcoded-properties"}
                else external_rule_id("semgrep", self.check_id.rsplit(".", 1)[-1])
            ),
            tool_message=self.message,
            presentation=FindingPresentation(
                identity=None,
                title=self.message,
                category=self.check_id,
                sources=tuple(
                    replace(source, file=str(file))
                    for source in source_excerpt(self.path.parent, self.path.name, self.line)
                ),
            ),
        )


@dataclass(frozen=True, slots=True)
class SemgrepScan:
    findings: tuple[SemgrepFinding, ...]


async def run_semgrep(
    target_dir: TargetPath, rules_path: TargetPath, *, cache: ExtractionCache | None = None
) -> SemgrepScan:
    key = Path(rules_path).name
    if cache is not None and Path(target_dir).resolve() == cache.target:
        async with cache.scan_locks.setdefault(key, asyncio.Lock()):
            if key not in cache.scans:
                cache.scans[key] = await _scan(target_dir, (Path(rules_path),))
            return cache.scans[key]
    return await _scan(target_dir, (Path(rules_path),))


async def run_semgrep_many(
    target_dir: TargetPath, rules: tuple[Path, ...], *, cache: ExtractionCache
) -> None:
    if Path(target_dir).resolve() != cache.target:
        raise ValueError("Scan cache belongs to a different target")
    if len({p.name for p in rules}) != len(rules):
        raise ValueError("Duplicate Semgrep rule configuration")
    async with AsyncExitStack() as locks:
        for rule in sorted(rules):
            await locks.enter_async_context(cache.scan_locks.setdefault(rule.name, asyncio.Lock()))
        missing = tuple(rule for rule in rules if rule.name not in cache.scans)
        if not missing:
            return
        owners: dict[str, str] = {}
        for rule in missing:
            document = yaml.safe_load(rule.read_text())
            for entry in document["rules"]:
                identity = entry["id"]
                if not isinstance(identity, str) or identity in owners:
                    raise ScanError("Invalid or duplicate Semgrep rule identity")
                owners[identity] = rule.name
        scan = await _scan(target_dir, missing)
        grouped: dict[str, list[SemgrepFinding]] = {rule.name: [] for rule in missing}
        for finding in scan.findings:
            matches = [
                key
                for key in owners
                if finding.check_id == key or finding.check_id.endswith("." + key)
            ]
            if len(matches) != 1:
                raise ScanError("Semgrep returned an unknown or ambiguous rule identity")
            grouped[owners[matches[0]]].append(finding)
        cache.scans.update((key, SemgrepScan(tuple(values))) for key, values in grouped.items())


async def _scan(target_dir: TargetPath, rules: tuple[Path, ...]) -> SemgrepScan:
    async with analyzer_slot("semgrep"):
        return await _scan_process(target_dir, rules)


async def _scan_process(target_dir: TargetPath, rules: tuple[Path, ...]) -> SemgrepScan:
    executable = shutil.which("semgrep")
    if not executable:
        raise ScanError("Semgrep is not available on PATH. Install the project dependencies.")
    target = Path(target_dir).resolve()
    cmd = [
        executable,
        "scan",
        "--json",
        # Verbose JSON includes skipped-input reasons; stderr is never published.
        "--verbose",
        "--metrics=off",
        "--strict",
        "--max-target-bytes=0",
        # MAZE selects inputs; target ignore files must not hide captured facts.
        "--no-git-ignore",
        "--x-ignore-semgrepignore-files",
    ]
    for rule in rules:
        cmd.extend(["--config", str(rule)])
    if jobs := positive_environment("MAZE_SEMGREP_JOBS"):
        cmd.extend(["--jobs", str(jobs)])
    for pattern in SCAN_EXCLUSIONS:
        cmd.extend(["--exclude", pattern])
    cmd.append(str(target))
    returncode, stdout = await capture(*cmd, timeout=SCAN_TIMEOUT_SECONDS)
    if returncode != 0:
        # Tool diagnostics may include source containing database credentials.
        raise ScanError(
            f"Semgrep failed with exit code {returncode}; check rules and target parsing."
        )
    try:
        result = json.loads(stdout)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ScanError("Semgrep returned invalid JSON.") from exc
    if not isinstance(result, dict) or not isinstance(result.get("results"), list):
        raise ScanError("Semgrep returned an invalid result structure.")
    if result.get("errors"):
        raise ScanError(
            f"Semgrep reported {len(result['errors'])} scan error(s); analysis is incomplete."
        )
    paths = result.get("paths")
    if not isinstance(paths, dict) or not isinstance(paths.get("skipped"), list):
        raise ScanError("Semgrep returned invalid scan coverage.")
    for skipped in paths["skipped"]:
        if not isinstance(skipped, dict) or not isinstance(skipped.get("reason"), str):
            raise ScanError("Semgrep returned invalid scan coverage.")
        if skipped["reason"] == "exceeded_size_limit":
            raise ScanError(
                "Semgrep skipped input files exceeding its size limit; analysis is incomplete."
            )
    try:
        findings = tuple(SemgrepFinding.from_json(finding) for finding in result["results"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ScanError("Semgrep returned a malformed finding.") from exc
    return SemgrepScan(
        tuple(
            finding
            for finding in findings
            if not EXCLUDED_LAYOUT.intersection(
                layout_parts(finding.path.relative_to(target).parts[:-1])
            )
        )
    )
