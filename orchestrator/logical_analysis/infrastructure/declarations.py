"""Optional model-only declaration review; no runtime or architectural mandate."""

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.application import ApplicationModel
from orchestrator.core.discovery.declarations import DeclarationKind
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.logical_analysis.infrastructure.base import InfraAnalysisValidator


class CiDeclarationValidator(InfraAnalysisValidator):
    check_id = LogicalCheckId.CI_DECLARATIONS
    specificity_name = "CI declarations"
    description = "Review bounded local CI declarations; hosted success remains unknown."
    kind = DeclarationKind.CI
    rule = RuleId.CI_DECLARATION

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        fact = next((f for f in model.declarations if f.kind is self.kind), None)
        if fact is None:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="Declaration inventory was not acquired.",
            )
        violations: tuple[Violation, ...] = ()
        if not fact.witnesses and not fact.coverage:
            violations = (
                Violation(
                    severity=Severity.WARNING,
                    rule_id=self.rule,
                    file=".",
                    line_number=0,
                    line_content="",
                    issue="No recognized local CI declaration; review external pipeline ownership before adding one."
                    if self.kind is DeclarationKind.CI
                    else "No recognized local gateway declaration; review whether this architecture needs a gateway or uses external routing. A gateway is not mandatory.",
                ),
            )
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            violations=violations,
            coverage=fact.coverage,
            notes=tuple(
                f"{w.kind} declaration: {w.file}:{w.line}; source declaration only, runtime behavior unverified."
                for w in fact.witnesses
            ),
        )


class GatewayDeclarationValidator(CiDeclarationValidator):
    check_id = LogicalCheckId.GATEWAY_DECLARATIONS
    specificity_name = "Gateway declarations"
    description = "Review bounded gateway declarations; a gateway is not mandatory."
    kind = DeclarationKind.GATEWAY
    rule = RuleId.GATEWAY_DECLARATION

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        # A gateway routes between services; a single-service application has nothing to route.
        if len(model.services) < 2:
            return ValidationResult(
                validator_name=self.name,
                check_id=self.check_id,
                skipped_reason="Gateway review needs at least two application services.",
            )
        return await super().validate(model)
