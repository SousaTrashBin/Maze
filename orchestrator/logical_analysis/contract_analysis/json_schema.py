from pathlib import Path

from orchestrator.core.analysis.base_validator import ValidationScope
from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.core.source import source_excerpt
from orchestrator.logical_analysis.contract_analysis.base_contract import ContractAnalysisValidator


class JsonSchemaValidator(ContractAnalysisValidator):
    check_id = LogicalCheckId.JSON_VALIDATION

    """Checks payload parameters for cascaded Bean Validation annotations."""

    scope = ValidationScope.SERVICE

    @property
    def specificity_name(self) -> str:
        return "JSON Body Validation Annotations"

    @property
    def description(self) -> str:
        return "Checks complex JSON body parameters for declared validation annotations."

    async def validate_context(self, context: AnalysisContext) -> ValidationResult:
        target_dir = context.target
        facts = await context.rest()
        coverage = [
            c
            for c in facts.coverage
            if "JavaParser" in c.detail or c.reason is CoverageReason.UNSUPPORTED_SOURCE
        ]
        violations = []
        for payload in facts.payloads:
            if payload.json is False:
                continue
            if payload.json is None:
                coverage.append(
                    CoverageIssue(
                        CoverageReason.UNKNOWN_SCHEMA,
                        payload.file,
                        payload.line,
                        f"Request media type for parameter '{payload.parameter}' is unresolved; JSON validation applicability is unknown.",
                    )
                )
            elif not payload.validated:
                violations.append(
                    Violation(
                        rule_id=RuleId.JSON_VALIDATION,
                        severity=Severity.WARNING,
                        file=payload.file,
                        line_number=payload.line,
                        line_content="",
                        presentation=FindingPresentation(
                            sources=source_excerpt(
                                Path(target_dir).resolve(),
                                payload.file,
                                payload.line,
                                payload.service,
                            ),
                            # These facts lack method/parameter columns; two
                            # same-line declarations can otherwise collide.
                            identity=None,
                            title="JSON body without declared cascaded validation",
                            category="validation annotation",
                            entities=(
                                ReportEntity("Service", payload.service),
                                ReportEntity("Parameter", f"{payload.type} {payload.parameter}"),
                                ReportEntity("Declaration", f"{payload.file}:{payload.line}"),
                            ),
                        ),
                        issue=f"Complex JSON body parameter '{payload.parameter}' has no declared @Valid/@Validated annotation.",
                    )
                )
        return ValidationResult(
            validator_name=self.name,
            check_id=self.check_id,
            capabilities=tuple(c for c in facts.capabilities if c.check_id == self.check_id),
            violations=tuple(violations),
            coverage=tuple(coverage),
            notes=(
                "JSON validation checks explicit Spring/Quarkus bodies and bounded JAX-RS entity parameters; form/model parameters and binary/scalar inputs are excluded. Media expressions retain gaps. An annotation does not prove DTO constraints or custom validation are complete.",
            ),
        )
