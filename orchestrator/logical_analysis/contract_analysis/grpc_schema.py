"""Lightweight protobuf hygiene checks, independent of service execution."""

import re
from dataclasses import dataclass
from pathlib import Path

from orchestrator.core.analysis.base_validator import ValidationScope
from orchestrator.core.analysis.checks import LogicalCheckId
from orchestrator.core.analysis.context import AnalysisContext
from orchestrator.core.discovery.services import owner
from orchestrator.core.presentation import FindingPresentation, ReportEntity
from orchestrator.core.results import Severity, ValidationResult, Violation
from orchestrator.core.rules import RuleId
from orchestrator.logical_analysis.contract_analysis.base_contract import ContractAnalysisValidator

COMMENTS_OR_STRINGS = re.compile(
    r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|/\*.*?\*/|//[^\n]*""", re.DOTALL
)
SYNTAX_DECLARATION = re.compile(
    r"""(?:syntax\s*=\s*['"]proto[23]['"]|edition\s*=\s*['"][0-9]+['"])\s*;"""
)
PACKAGE_DECLARATION = re.compile(r"\bpackage\s+[a-zA-Z0-9_.]+\s*;")
JAVA_PACKAGE = re.compile(r"""\boption\s+java_package\s*=\s*['"][a-zA-Z0-9_.]+['"]\s*;""")
IGNORED_DIRECTORIES = frozenset({".git", ".github", "target", "build", "test", "tests"})


@dataclass(frozen=True, slots=True)
class ProtoDeclarations:
    has_syntax: bool
    has_package: bool
    has_java_package: bool

    @classmethod
    def parse(cls, content: str) -> "ProtoDeclarations":
        content = COMMENTS_OR_STRINGS.sub(
            lambda match: (
                match[0] if match[0].startswith(('"', "'")) else "\n" * match[0].count("\n")
            ),
            content,
        )
        return cls(
            bool(SYNTAX_DECLARATION.search(content)),
            bool(PACKAGE_DECLARATION.search(content)),
            bool(JAVA_PACKAGE.search(content)),
        )


class GrpcSchemaValidator(ContractAnalysisValidator):
    check_id = LogicalCheckId.PROTOBUF_DECLARATIONS

    scope = ValidationScope.SERVICE

    @property
    def specificity_name(self) -> str:
        return "Protobuf Declaration Hygiene"

    @property
    def description(self) -> str:
        return "Checks protobuf syntax/edition and namespace declarations."

    @staticmethod
    def _java_service(
        target: Path, relative: Path, *, context: AnalysisContext | None = None
    ) -> bool:
        context = context if context is not None else AnalysisContext.for_target(target)
        services = context.services()
        name = owner(relative.as_posix(), services)
        root = next((target / s.root for s in services if s.name == name), target)
        return (root / "pom.xml").is_file() or (root / "src/main/java").is_dir()

    async def validate_context(self, context: AnalysisContext) -> ValidationResult:
        target = context.target
        violations = []
        for path in sorted(target.rglob("*.proto")):
            relative = path.relative_to(target)
            if any(part in IGNORED_DIRECTORIES for part in relative.parts):
                continue
            try:
                declarations = ProtoDeclarations.parse(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError) as exc:
                raise ValueError(f"Cannot read proto file: {relative}") from exc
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
                    self._java_service(target, relative, context=context)
                    and not declarations.has_java_package,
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
                                identity=(relative.as_posix(),),
                                title="Protobuf declaration hygiene",
                                category=snippet,
                                entities=(
                                    ReportEntity("Contract", relative.as_posix()),
                                    ReportEntity(
                                        "Service",
                                        owner(relative.as_posix(), context.services())
                                        or "owner unresolved",
                                    ),
                                ),
                            ),
                            issue=message,
                        )
                    )
        return self.result(violations)
