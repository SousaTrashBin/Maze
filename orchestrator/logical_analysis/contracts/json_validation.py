import re

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.application import ApplicationModel
from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.core.source import source_excerpt
from orchestrator.logical_analysis.contracts.base import ContractAnalysisValidator

_SCALAR_COLLECTION = re.compile(
    r"(?:java\.util\.)?(?:List|ArrayList|Set|HashSet|Collection)"
    r"\s*<\s*(?:java\.lang\.)?(?:String|Boolean|Byte|Short|Integer|Long|Float|Double|Character)\s*>"
)


class JsonSchemaValidator(ContractAnalysisValidator):
    check_id = LogicalCheckId.JSON_VALIDATION

    """Checks payload parameters for cascaded Bean Validation annotations."""

    @property
    def specificity_name(self) -> str:
        return "JSON Body Validation Annotations"

    @property
    def description(self) -> str:
        return "Checks complex JSON body parameters for declared validation annotations."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        facts = model.rest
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
                scalar = bool(_SCALAR_COLLECTION.fullmatch(payload.type))
                violations.append(
                    Violation(
                        rule_id=RuleId.JSON_VALIDATION,
                        # Bean validation does not cascade into scalar elements; size/element
                        # constraints remain guidance, not a missing @Valid.
                        severity=Severity.INFO if scalar else Severity.WARNING,
                        file=payload.file,
                        line_number=payload.line,
                        line_content="",
                        presentation=FindingPresentation(
                            sources=source_excerpt(
                                model.source_files,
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
                                *(
                                    (
                                        ReportEntity(
                                            "Body kind", "scalar collection (declared type)"
                                        ),
                                    )
                                    if scalar
                                    else ()
                                ),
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
                "JSON validation checks explicit Spring/Quarkus bodies and bounded JAX-RS entity parameters; form/model parameters and binary/scalar inputs are excluded. Media expressions retain gaps. Annotation absence does not prove input is unvalidated: manual guards and custom validation are not assessed. An annotation does not prove useful DTO constraints or complete validation.",
            ),
        )
