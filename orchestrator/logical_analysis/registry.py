"""Logical validator registry, independent of command-line and pipeline APIs."""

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
from orchestrator.logical_analysis.infrastructure.catalog_smells import (
    EsbUsageValidator,
    InsufficientMonitoringValidator,
    LocalLoggingValidator,
    ManualConfigurationValidator,
    MicroserviceGreedyValidator,
    MultipleInstancesPerHostValidator,
    NoHealthCheckValidator,
    ServiceIntimacyValidator,
    TimeoutsValidator,
    TooManyStandardsValidator,
    WrongCutsValidator,
)
from orchestrator.logical_analysis.infrastructure.client_resilience import ClientResilienceValidator
from orchestrator.logical_analysis.infrastructure.declarations import (
    CiDeclarationValidator,
    GatewayDeclarationValidator,
)
from orchestrator.logical_analysis.infrastructure.hardcoded_endpoints import (
    HardcodedEndpointsValidator,
)
from orchestrator.logical_analysis.infrastructure.health import HealthDeclarationValidator
from orchestrator.logical_analysis.infrastructure.observability import (
    ObservabilityDeclarationValidator,
)
from orchestrator.logical_analysis.infrastructure.service_size import ServiceSizeValidator
from orchestrator.logical_analysis.infrastructure.shared_libraries import SharedLibrariesValidator
from orchestrator.logical_analysis.infrastructure.shared_persistency import (
    SharedPersistencyValidator,
)


def build_validators(
    *,
    chain_length: int = 4,
    hub_degree: int = 5,
) -> tuple[BaseValidator, ...]:
    if chain_length < 2:
        raise ValueError("chain_length must be >= 2")
    if hub_degree < 1:
        raise ValueError("hub_degree must be >= 1")
    validators: list[BaseValidator] = [
        HardcodedEndpointsValidator(),
        ClientResilienceValidator(),
        SharedPersistencyValidator(),
        SharedLibrariesValidator(),
        ApiVersioningValidator(),
        BufCompatibilityValidator(),
        OpenApiDiffValidator(),
        ProviderSpecDriftValidator(),
        RestCompatibilityValidator(),
        OpenApiSchemaValidator(),
        GrpcSchemaValidator(),
        JsonSchemaValidator(),
        ControllerLayeringValidator(),
        CiDeclarationValidator(),
        GatewayDeclarationValidator(),
        HealthDeclarationValidator(),
        ServiceSizeValidator(),
        ObservabilityDeclarationValidator(),
        EsbUsageValidator(),
        TooManyStandardsValidator(),
        WrongCutsValidator(),
        ServiceIntimacyValidator(),
        ManualConfigurationValidator(),
        MultipleInstancesPerHostValidator(),
        NoHealthCheckValidator(),
        LocalLoggingValidator(),
        InsufficientMonitoringValidator(),
        TimeoutsValidator(),
        MicroserviceGreedyValidator(),
    ]
    validators.extend(
        (
            CyclicDependencyValidator(),
            MessageChainsValidator(chain_length),
            HublikeDependencyValidator(hub_degree),
            ChattyCallsValidator(),
        )
    )
    return tuple(validators)
