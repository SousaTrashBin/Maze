from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.application import ApplicationModel
from orchestrator.core.coverage import CoverageReason
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.core.source import source_excerpt
from orchestrator.logical_analysis.contracts.base import ContractAnalysisValidator


class ControllerLayeringValidator(ContractAnalysisValidator):
    check_id = LogicalCheckId.CONTROLLER_LAYERING

    """Declaration-level controller layering candidates."""

    @property
    def specificity_name(self) -> str:
        return "Controller Layering Candidates"

    @property
    def description(self) -> str:
        return "Detects controller repository fields without a detected service/use-case field."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        facts = model.rest
        violations = []
        clients = {
            c.qualified_name.rsplit(".", 1)[-1] for c in model.java.clients if c.qualified_name
        }
        for controller in facts.controllers:
            has_repository = any(
                (simple := field.split("<", 1)[0].rsplit(".", 1)[-1]).endswith("Repository")
                and simple not in clients
                for field in controller.fields
            )
            has_service = any(
                field.split("<", 1)[0].rsplit(".", 1)[-1].endswith(("Service", "UseCase"))
                for field in controller.fields
            )
            if has_repository and not has_service:
                sources = list(
                    source_excerpt(
                        model.source_files, controller.file, controller.line, controller.service
                    )
                )
                entities = [
                    ReportEntity("Service", controller.service),
                    ReportEntity("Controller", controller.name),
                    ReportEntity("Declaration", f"{controller.file}:{controller.line}"),
                ]
                for repository in controller.repositories:
                    entities.append(ReportEntity("Repository type", repository.type))
                    for line in (repository.line, *(call.line for call in repository.calls)):
                        sources.extend(
                            source_excerpt(
                                model.source_files, controller.file, line, controller.service
                            )
                        )
                    for call in repository.calls:
                        entities.append(
                            ReportEntity(
                                "Direct repository call",
                                f"{repository.name}.{call.name} at {controller.file}:{call.line}:{call.column}",
                            )
                        )
                violations.append(
                    Violation(
                        rule_id=RuleId.CONTROLLER_LAYERING,
                        severity=Severity.WARNING,
                        file=controller.file,
                        line_number=controller.line,
                        line_content="",
                        presentation=FindingPresentation(
                            sources=tuple(dict.fromkeys(sources)),
                            identity=(
                                controller.service,
                                controller.file,
                                str(controller.line),
                                controller.name,
                            ),
                            title="Controller layering candidate",
                            category="repository field without service/use-case field",
                            entities=tuple(entities),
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
                "This is a declaration-level layering heuristic, not proof of CRUD-oriented service decomposition; qualified repository types and direct field calls are source witnesses, not execution evidence. Inherited dependencies, constructor parameters without declared fields, aliases and active-record patterns are not modeled.",
            ),
        )
