"""Translate command-line options into the shared logical validator registry."""

from orchestrator.cli.options import AnalysisOptions
from orchestrator.core.analysis.base_validator import BaseValidator
from orchestrator.logical_analysis.registry import build_validators as logical_validators


def build_validators(options: AnalysisOptions) -> tuple[BaseValidator, ...]:
    return logical_validators(
        groups=options.groups,
        baseline=options.baseline,
        chain_length=options.chain_length,
        hub_degree=options.hub_degree,
        include_supporting_checks=options.include_supporting_checks,
    )
