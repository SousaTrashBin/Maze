"""Origins and activation requirements for statically recovered evidence."""

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any


class EvidenceOrigin(StrEnum):
    DIRECT_SOURCE = "direct_source"
    FRAMEWORK_CONVENTION = "framework_convention"
    GENERATED_DECLARATION = "generated_declaration"
    DEPLOYMENT_DECLARATION = "deployment_declaration"


@dataclass(frozen=True, slots=True)
class EvidenceWitness:
    file: str
    line: int
    reason: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.file, str)
            or not self.file
            or Path(self.file).is_absolute()
            or ".." in Path(self.file).parts
            or type(self.line) is not int
            or self.line < 1
            or not isinstance(self.reason, str)
            or not self.reason
        ):
            raise ValueError("Invalid evidence witness")

    @classmethod
    def parse(cls, value: Any) -> "EvidenceWitness":
        if not isinstance(value, dict) or set(value) != {"file", "line", "reason"}:
            raise ValueError("Invalid evidence witness schema")
        return cls(**value)


@dataclass(frozen=True, slots=True)
class ActivationCondition:
    application: str
    kind: str
    expression: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.application, str)
            or not self.application
            or self.kind not in {"profile", "property", "registration", "custom"}
            or not isinstance(self.expression, str)
            or not self.expression
        ):
            raise ValueError("Invalid evidence activation condition")

    @classmethod
    def parse(cls, value: Any) -> "ActivationCondition":
        if not isinstance(value, dict) or set(value) != {"application", "kind", "expression"}:
            raise ValueError("Invalid activation condition schema")
        return cls(**value)
