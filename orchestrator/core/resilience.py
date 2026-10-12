"""Typed direct-client protection evidence for research adapters."""

import hashlib
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ProtectionEvidence:
    kind: str
    file: str
    line: int
    key: str
    detail: str


@dataclass(frozen=True, slots=True)
class ClientResilience:
    source: str
    destination: str | None
    file: str
    line: int
    column: int
    declaration_line: int
    client: str
    operation: str
    framework: str
    timeout: bool | None
    circuit_breaker: bool | None
    evidence: tuple[ProtectionEvidence, ...]
    coverage: tuple[str, ...]

    @property
    def evidence_id(self) -> str:
        return (
            "operation-"
            + hashlib.sha256(
                f"{self.source}\0{self.file}\0{self.line}\0{self.column}".encode()
            ).hexdigest()
        )
