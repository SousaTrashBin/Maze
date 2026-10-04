from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from orchestrator.core.base_validator import TargetPath, ValidationScope
from orchestrator.core.models import Severity, ValidationResult, Violation
from orchestrator.core.scanner import SemgrepFinding, run_semgrep
from orchestrator.core.source import read_source_line, rule_path
from orchestrator.logical_analysis.contract_analysis.base_contract import ContractAnalysisValidator


@dataclass(slots=True)
class ControllerDependencies:
    repositories: list[SemgrepFinding] = field(default_factory=list)
    has_service: bool = False


class CrudyServiceValidator(ContractAnalysisValidator):
    scope = ValidationScope.SERVICE

    @property
    def specificity_name(self) -> str:
        return "Crudy Service"

    @property
    def description(self) -> str:
        return "Detects controller repository fields without a detected service/use-case field."

    async def validate(self, target_dir: TargetPath) -> ValidationResult:
        scan = await run_semgrep(target_dir, rule_path("crudy-service-rules.yml"))
        controllers: dict[Path, ControllerDependencies] = defaultdict(ControllerDependencies)
        for finding in scan.findings:
            if finding.check_id.endswith("crudy-service-repo"):
                controllers[finding.path].repositories.append(finding)
            elif finding.check_id.endswith("crudy-service-service"):
                controllers[finding.path].has_service = True
        violations = []
        for path, dependencies in controllers.items():
            if not dependencies.repositories or dependencies.has_service:
                continue
            finding = dependencies.repositories[0]
            violations.append(
                Violation(
                    severity=Severity.WARNING,
                    file=str(path.relative_to(Path(target_dir).resolve())),
                    line_number=finding.line,
                    line_content=read_source_line(path, finding.line),
                    issue=f"Crudy Service Smell: '{path.name}' injects a repository without a detected service/use-case layer.",
                )
            )
        return self.result(violations)
