import hashlib
import re
from dataclasses import replace
from pathlib import Path

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from orchestrator.core.analysis.base_validator import ValidationScope
from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.discovery.compose import COMPOSE_NAMES
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import ValidationResult
from orchestrator.logical_analysis.infrastructure.base import InfraAnalysisValidator


def _local_probe_lines(path: Path) -> frozenset[int]:
    """Exclude only recognized local probes; unknown YAML retains every finding."""
    if path.suffix not in {".yaml", ".yml"}:
        return frozenset()
    try:
        root = yaml.compose(path.read_text(), Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        return frozenset()

    def field(node: Node | None, name: str) -> Node | None:
        return (
            next((v for k, v in node.value if k.value == name), None)
            if isinstance(node, MappingNode)
            else None
        )

    def scalars(node: Node | None) -> list[ScalarNode]:
        if isinstance(node, ScalarNode):
            return [node]
        if isinstance(node, SequenceNode):
            return [s for child in node.value for s in scalars(child)]
        return []

    candidates: list[Node | None] = []
    if path.name in COMPOSE_NAMES:
        services = field(root, "services")
        if isinstance(services, MappingNode):
            candidates.extend(field(field(v, "healthcheck"), "test") for _, v in services.value)
    jobs = field(root, "scrape_configs")
    if isinstance(jobs, SequenceNode):
        for job in jobs.value:
            name = field(job, "job_name")
            configurations = field(job, "static_configs")
            if (
                isinstance(name, ScalarNode)
                and name.value == "prometheus"
                and isinstance(configurations, SequenceNode)
            ):
                candidates.extend(
                    field(configuration, "targets") for configuration in configurations.value
                )
    lines: set[int] = set()
    for candidate in candidates:
        values = scalars(candidate)
        endpoints = [
            m
            for scalar in values
            for m in re.findall(r"localhost|\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}\b", scalar.value)
        ]
        if endpoints and all(v == "localhost" or v.startswith("127.") for v in endpoints):
            for scalar in values:
                lines.update(
                    range(
                        scalar.start_mark.line + 1,
                        scalar.end_mark.line + 1 + int(scalar.end_mark.column > 0),
                    )
                )
    return frozenset(lines)


class HardcodedEndpointsValidator(InfraAnalysisValidator):
    check_id = LogicalCheckId.HARDCODED_ENDPOINTS

    scope = ValidationScope.SERVICE

    @property
    def specificity_name(self) -> str:
        return "Hardcoded Endpoints"

    @property
    def description(self) -> str:
        return "Scans source and configuration for hardcoded IP addresses or localhost."

    async def validate_context(self, context: AnalysisContext) -> ValidationResult:
        target_dir = context.target
        scan = await context.scan("infra-rules.yml")
        target = Path(target_dir).resolve()
        findings = []
        local_probes: dict[Path, frozenset[int]] = {}
        for finding in scan.findings:
            if finding.path not in local_probes:
                local_probes[finding.path] = _local_probe_lines(finding.path)
            if finding.line in local_probes[finding.path]:
                continue
            violation = finding.to_violation()
            relative = (
                finding.path.relative_to(target).as_posix()
                if finding.path.is_relative_to(target)
                else finding.path.as_posix()
            )
            findings.append(
                replace(
                    violation,
                    presentation=FindingPresentation(
                        identity=(
                            str(violation.rule_id or self.check_id),
                            hashlib.sha256(violation.line_content.strip().encode()).hexdigest(),
                        ),
                        sources=violation.presentation.sources if violation.presentation else (),
                        title=violation.issue or "Hardcoded endpoint finding",
                        category=violation.rule_id or self.check_id,
                        entities=(
                            ReportEntity("Source", f"{relative}:{finding.line}"),
                            ReportEntity("Literal source evidence", violation.line_content),
                        ),
                    ),
                )
            )
        return self.result(findings)
