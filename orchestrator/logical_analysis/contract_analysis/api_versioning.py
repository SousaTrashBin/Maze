import re
from pathlib import Path

from orchestrator.core.base_validator import TargetPath, ValidationScope
from orchestrator.core.config import read_config
from orchestrator.core.models import ValidationResult
from orchestrator.core.scanner import run_semgrep
from orchestrator.core.services import discover_services, owner
from orchestrator.core.source import rule_path
from orchestrator.logical_analysis.contract_analysis.base_contract import ContractAnalysisValidator

VERSION_PATH_PROPERTIES = (
    "server.servlet.context-path",
    "spring.mvc.servlet.path",
    "spring.webflux.base-path",
    "quarkus.http.root-path",
    "quarkus.resteasy.path",
    "quarkus.resteasy-reactive.path",
)
VERSION_SEGMENT = re.compile(r"/v[0-9]+(?:/|$)")


class ApiVersioningValidator(ContractAnalysisValidator):
    scope = ValidationScope.SERVICE

    @property
    def specificity_name(self) -> str:
        return "No API Versioning"

    @property
    def description(self) -> str:
        return "Checks REST endpoint paths and their service's default version prefix."

    @staticmethod
    def _versioned_services(target: Path) -> set[Path]:
        services = [target / service.root for service in discover_services(target)]
        versioned = set()
        for service in services:
            resources = service / "src/main/resources"
            config = read_config(resources) if resources.is_dir() else {}
            if any(VERSION_SEGMENT.search(config.get(key, "")) for key in VERSION_PATH_PROPERTIES):
                versioned.add(service)
        return versioned

    async def validate(self, target_dir: TargetPath) -> ValidationResult:
        target = Path(target_dir).resolve()
        versioned = self._versioned_services(target)
        services = discover_services(target)
        scan = await run_semgrep(target, rule_path("contract-rules.yml"))
        violations = []
        for finding in scan.findings:
            relative = finding.path.relative_to(target)
            service_name = owner(relative.as_posix(), services)
            service_root = next(
                (target / s.root for s in services if s.name == service_name), target
            )
            if service_root not in versioned:
                violations.append(finding.to_violation())
        return self.result(violations)
