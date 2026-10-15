from dataclasses import dataclass
from pathlib import Path

from orchestrator.core.analysis.policy import ExtractionMode
from orchestrator.core.contracts.generation import ContractSource
from orchestrator.logical_analysis.registry import AnalysisGroup
from orchestrator.reporting.grouping import ReportView


@dataclass(frozen=True, slots=True, kw_only=True)
class AnalysisOptions:
    target: Path
    groups: frozenset[AnalysisGroup]
    baseline: Path | None = None
    chain_length: int = 4
    hub_degree: int = 5
    no_color: bool = False
    view: ReportView = ReportView.OVERVIEW
    include_supporting_checks: bool = False
    use_code2dfd: bool | None = None
    extraction_mode: ExtractionMode = ExtractionMode.RESEARCH
    contract_source: ContractSource = ContractSource.AUTO
    generation_manifest: Path | None = None
    deployment_manifest: Path | None = None

    def __post_init__(self) -> None:
        if self.chain_length < 2:
            raise ValueError("chain_length must be >= 2")
        if self.hub_degree < 1:
            raise ValueError("hub_degree must be >= 1")
