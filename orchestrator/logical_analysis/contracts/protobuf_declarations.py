"""Lightweight protobuf hygiene checks, independent of service execution."""

from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.application import ApplicationModel
from orchestrator.core.discovery.services import owner
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.logical_analysis.contracts.base import ContractAnalysisValidator


class GrpcSchemaValidator(ContractAnalysisValidator):
    check_id = LogicalCheckId.PROTOBUF_DECLARATIONS

    @property
    def specificity_name(self) -> str:
        return "Protobuf Declaration Hygiene"

    @property
    def description(self) -> str:
        return "Checks protobuf syntax/edition and namespace declarations."

    async def validate(self, model: ApplicationModel) -> ValidationResult:
        violations = []
        for declaration in model.proto_declarations:
            relative = declaration.file
            declarations = declaration
            checks = (
                (
                    not declarations.has_syntax,
                    "Missing syntax/edition declaration",
                    RuleId.PROTO_SYNTAX,
                    "Proto syntax/edition is implicit or unrecognized. Proto2, proto3 and editions are valid; this is a hygiene check.",
                ),
                (
                    not declarations.has_package,
                    "Missing package declaration",
                    RuleId.PROTO_PACKAGE,
                    "Protobuf file has no package declaration; review namespace collisions.",
                ),
                (
                    declaration.java_service and not declarations.has_java_package,
                    "Missing java_package option",
                    RuleId.PROTO_JAVA_PACKAGE,
                    "Consider an explicit java_package namespace for Java generation.",
                ),
            )
            for missing, snippet, rule_id, message in checks:
                if missing:
                    violations.append(
                        Violation(
                            severity=Severity.WARNING,
                            rule_id=rule_id,
                            file=str(relative),
                            line_number=0,
                            line_content="",
                            presentation=FindingPresentation(
                                identity=(relative,),
                                title="Protobuf declaration hygiene",
                                category=snippet,
                                entities=(
                                    ReportEntity("Contract", relative),
                                    ReportEntity(
                                        "Service",
                                        owner(relative, model.services) or "owner unresolved",
                                    ),
                                ),
                            ),
                            issue=message,
                        )
                    )
        return self.result(violations)
