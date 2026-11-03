"""Select captured provider contracts without consulting source files."""

from dataclasses import dataclass
from typing import Any

from orchestrator.core.application import ApplicationModel
from orchestrator.core.contracts.generation import (
    ContractSource,
    GenerationEngine,
    generation_coverage,
)
from orchestrator.core.coverage import CoverageIssue


@dataclass(frozen=True, slots=True)
class ContractSelection:
    service: str
    source: ContractSource
    engine: GenerationEngine | None = None


@dataclass(frozen=True, slots=True)
class ContractFacts:
    specs: dict[str, dict[str, Any]]
    paths: dict[str, tuple[str, ...]]
    coverage: tuple[CoverageIssue, ...]
    selections: tuple[ContractSelection, ...] = ()


def contract_facts(
    model: ApplicationModel, *, baseline: bool = False, prefer_declared: bool = False
) -> ContractFacts:
    documents = model.baseline_contracts if baseline else model.contracts
    generated = model.baseline_generated_contracts if baseline else model.generated_contracts
    specs = {document.service: document.decode() for document in documents}
    paths = {document.service: document.paths for document in documents}
    selections = {
        document.service: ContractSelection(document.service, ContractSource.DECLARED)
        for document in documents
    }
    for contract in generated:
        if prefer_declared and contract.service in specs:
            continue
        specs[contract.service] = contract.decode()
        paths[contract.service] = ()
        selections[contract.service] = ContractSelection(
            contract.service, ContractSource.GENERATED, contract.engine
        )
    coverage = (
        (*model.baseline_contract_coverage, *(generation_coverage(c) for c in generated))
        if baseline
        else model.contract_coverage
    )
    return ContractFacts(
        specs, paths, tuple(coverage), tuple(selections[name] for name in sorted(selections))
    )
