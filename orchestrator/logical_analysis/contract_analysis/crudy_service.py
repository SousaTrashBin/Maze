from pathlib import Path

from orchestrator.core.base_validator import TargetPath, ValidationScope
from orchestrator.core.checks import LogicalCheckId
from orchestrator.core.coverage import CoverageReason
from orchestrator.core.models import Severity, ValidationResult, Violation
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.rest import rest_facts
from orchestrator.core.rules import RuleId
from orchestrator.core.source import source_excerpt
from orchestrator.logical_analysis.contract_analysis.base_contract import ContractAnalysisValidator


class CrudyServiceValidator(ContractAnalysisValidator):
    check_id = LogicalCheckId.CONTROLLER_LAYERING

    """Legacy API name for controller layering, not CRUD service decomposition."""

    scope = ValidationScope.SERVICE

    @property
    def specificity_name(self) -> str:
        return "Controller Layering Candidates"

    @property
    def description(self) -> str:
        return "Detects controller repository fields without a detected service/use-case field."

    async def validate(self, target_dir: TargetPath) -> ValidationResult:
        target = Path(target_dir).resolve()
        facts = await rest_facts(target)
        violations = []
        for controller in facts.controllers:
            has_repository = any(
                field.split("<", 1)[0].rsplit(".", 1)[-1].endswith("Repository")
                for field in controller.fields
            )
            has_service = any(
                field.split("<", 1)[0].rsplit(".", 1)[-1].endswith(("Service", "UseCase"))
                for field in controller.fields
            )
            if has_repository and not has_service:
                violations.append(
                    Violation(
                        rule_id=RuleId.CONTROLLER_LAYERING,
                        severity=Severity.WARNING,
                        file=controller.file,
                        line_number=controller.line,
                        line_content="",
                        presentation=FindingPresentation(
                            sources=source_excerpt(
                                target, controller.file, controller.line, controller.service
                            ),
                            identity=(
                                controller.service,
                                controller.file,
                                str(controller.line),
                                controller.name,
                            ),
                            title="Controller layering candidate",
                            category="repository field without service/use-case field",
                            entities=(
                                ReportEntity("Service", controller.service),
                                ReportEntity("Controller", controller.name),
                                ReportEntity("Declaration", f"{controller.file}:{controller.line}"),
                            ),
                        ),
                        issue=f"Controller layering candidate: '{controller.name}' declares a repository field without a declared service/use-case field.",
                    )
                )
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            capabilities=tuple(c for c in facts.capabilities if c.check_id == self.check_id),
            violations=tuple(violations),
            coverage=tuple(
                c
                for c in facts.coverage
                if "JavaParser" in c.detail or c.reason is CoverageReason.UNSUPPORTED_SOURCE
            ),
            notes=(
                "This is a declaration-level layering heuristic, not proof of CRUD-oriented service decomposition; inherited/constructor-only dependencies and active-record patterns are not modeled.",
            ),
        )
