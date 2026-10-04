"""One explicit place to add validators to the CLI's analysis groups."""

from orchestrator.cli.options import AnalysisGroup, AnalysisOptions
from orchestrator.core.base_validator import BaseValidator
from orchestrator.logical_analysis.contract_analysis.api_versioning import ApiVersioningValidator
from orchestrator.logical_analysis.contract_analysis.crudy_service import CrudyServiceValidator
from orchestrator.logical_analysis.contract_analysis.grpc_schema import GrpcSchemaValidator
from orchestrator.logical_analysis.contract_analysis.json_schema import JsonSchemaValidator
from orchestrator.logical_analysis.contract_analysis.openapi_diff import OpenApiDiffValidator
from orchestrator.logical_analysis.contract_analysis.openapi_schema import OpenApiSchemaValidator
from orchestrator.logical_analysis.graph_analysis.cyclic_dependency import CyclicDependencyValidator
from orchestrator.logical_analysis.graph_analysis.hublike_dependency import (
    HublikeDependencyValidator,
)
from orchestrator.logical_analysis.graph_analysis.message_chains import MessageChainsValidator
from orchestrator.logical_analysis.infra_analysis.hardcoded_endpoints import (
    HardcodedEndpointsValidator,
)
from orchestrator.logical_analysis.infra_analysis.shared_libraries import SharedLibrariesValidator
from orchestrator.logical_analysis.infra_analysis.shared_persistency import (
    SharedPersistencyValidator,
)


def build_validators(options: AnalysisOptions) -> tuple[BaseValidator, ...]:
    validators: list[BaseValidator] = []
    if AnalysisGroup.INFRASTRUCTURE in options.groups:
        validators.extend(
            (
                HardcodedEndpointsValidator(),
                SharedPersistencyValidator(),
                SharedLibrariesValidator(),
            )
        )
    if AnalysisGroup.CONTRACT in options.groups:
        validators.extend(
            (
                ApiVersioningValidator(),
                OpenApiSchemaValidator(),
                GrpcSchemaValidator(),
                JsonSchemaValidator(),
                CrudyServiceValidator(),
                OpenApiDiffValidator(options.baseline),
            )
        )
    if AnalysisGroup.GRAPH in options.groups:
        validators.extend(
            (
                CyclicDependencyValidator(),
                MessageChainsValidator(options.chain_length),
                HublikeDependencyValidator(options.hub_degree),
            )
        )
    return tuple(validators)
