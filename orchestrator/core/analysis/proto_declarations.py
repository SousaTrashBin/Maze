"""Parse declaration hygiene once while capturing protobuf source."""

import re
from dataclasses import dataclass

COMMENTS_OR_STRINGS = re.compile(
    r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|/\*.*?\*/|//[^\n]*""", re.DOTALL
)
SYNTAX_DECLARATION = re.compile(
    r"""(?:syntax\s*=\s*['"]proto[23]['"]|edition\s*=\s*['"][0-9]+['"])\s*;"""
)
PACKAGE_DECLARATION = re.compile(r"\bpackage\s+[a-zA-Z0-9_.]+\s*;")
JAVA_PACKAGE = re.compile(r"""\boption\s+java_package\s*=\s*['"][a-zA-Z0-9_.]+['"]\s*;""")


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
