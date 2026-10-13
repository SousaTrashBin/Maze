"""Logical validator registry, independent of command-line and pipeline APIs."""

from enum import StrEnum
from pathlib import Path

from orchestrator.core.analysis.base_validator import BaseValidator
from orchestrator.logical_analysis.contracts.api_versioning import ApiVersioningValidator
from orchestrator.logical_analysis.contracts.buf_compatibility import (
    BufCompatibilityValidator,
)
from orchestrator.logical_analysis.contracts.controller_layering import (
    ControllerLayeringValidator,
)
from orchestrator.logical_analysis.contracts.json_validation import JsonSchemaValidator
from orchestrator.logical_analysis.contracts.openapi_diff import OpenApiDiffValidator
from orchestrator.logical_analysis.contracts.openapi_tooling import OpenApiSchemaValidator
from orchestrator.logical_analysis.contracts.protobuf_declarations import GrpcSchemaValidator
from orchestrator.logical_analysis.contracts.provider_spec_drift import (
    ProviderSpecDriftValidator,
)
from orchestrator.logical_analysis.contracts.rest_compatibility import (
    RestCompatibilityValidator,
)
from orchestrator.logical_analysis.graph.chatty_calls import ChattyCallsValidator
from orchestrator.logical_analysis.graph.cyclic_dependency import CyclicDependencyValidator
from orchestrator.logical_analysis.graph.hublike_dependency import (
    HublikeDependencyValidator,
)
from orchestrator.logical_analysis.graph.message_chains import MessageChainsValidator
from orchestrator.logical_analysis.infrastructure.hardcoded_endpoints import (
    HardcodedEndpointsValidator,
)
from orchestrator.logical_analysis.infrastructure.shared_libraries import SharedLibrariesValidator
from orchestrator.logical_analysis.infrastructure.shared_persistency import (
    SharedPersistencyValidator,
)


class AnalysisGroup(StrEnum):
    INFRASTRUCTURE = "infra"
    CONTRACT = "contract"
    GRAPH = "graph"


def build_validators(
    *,
    groups: frozenset[AnalysisGroup] = frozenset(AnalysisGroup),
    baseline: Path | None = None,
    chain_length: int = 4,
    hub_degree: int = 5,
    include_supporting_checks: bool = False,
) -> tuple[BaseValidator, ...]:
    if chain_length < 2:
        raise ValueError("chain_length must be >= 2")
    if hub_degree < 1:
        raise ValueError("hub_degree must be >= 1")
    validators: list[BaseValidator] = []
    if AnalysisGroup.INFRASTRUCTURE in groups:
        validators.extend(
            (
                HardcodedEndpointsValidator(),
                SharedPersistencyValidator(),
                SharedLibrariesValidator(),
            )
        )
    if AnalysisGroup.CONTRACT in groups:
        validators.extend(
            (
                ApiVersioningValidator(),
                BufCompatibilityValidator(baseline),
                OpenApiDiffValidator(baseline),
                ProviderSpecDriftValidator(),
                RestCompatibilityValidator(),
            )
        )
        if include_supporting_checks:
            validators.extend(
                (
                    OpenApiSchemaValidator(),
                    GrpcSchemaValidator(),
                    JsonSchemaValidator(),
                    ControllerLayeringValidator(),
                )
            )
    if AnalysisGroup.GRAPH in groups:
        validators.extend(
            (
                CyclicDependencyValidator(),
                MessageChainsValidator(chain_length),
                HublikeDependencyValidator(hub_degree),
                ChattyCallsValidator(),
            )
        )
    return tuple(validators)
