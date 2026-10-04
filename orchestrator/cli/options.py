from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class AnalysisGroup(StrEnum):
    INFRASTRUCTURE = "infra"
    CONTRACT = "contract"
    GRAPH = "graph"


@dataclass(frozen=True, slots=True, kw_only=True)
class AnalysisOptions:
    target: Path
    groups: frozenset[AnalysisGroup]
    baseline: Path | None = None
    chain_length: int = 4
    hub_degree: int = 5
    no_color: bool = False

    def __post_init__(self) -> None:
        if self.chain_length < 2:
            raise ValueError("chain_length must be >= 2")
        if self.hub_degree < 1:
            raise ValueError("hub_degree must be >= 1")
