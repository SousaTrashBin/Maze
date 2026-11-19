"""Stable logical check identities and the gate's independently required inventory."""

from enum import StrEnum

from orchestrator.core.results import LogicalScope


class LogicalCheckId(StrEnum):
    CLIENT_RESILIENCE = "infra.client_resilience"
    HARDCODED_ENDPOINTS = "infra.hardcoded_endpoints"
    SHARED_PERSISTENCY = "infra.shared_persistency"
    SHARED_LIBRARIES = "infra.shared_libraries"
    API_VERSIONING = "contract.api_versioning"
    GRPC_COMPATIBILITY = "contract.grpc_compatibility"
    OPENAPI_DIFF = "contract.openapi_diff"
    PROVIDER_SPEC_DRIFT = "contract.provider_spec_drift"
    REST_COMPATIBILITY = "contract.rest_compatibility"
    CYCLIC_DEPENDENCY = "graph.cyclic_dependency"
    MESSAGE_CHAINS = "graph.message_chains"
    HUBLIKE_DEPENDENCY = "graph.hublike_dependency"
    CHATTY_CALLS = "graph.chatty_calls"
    OPENAPI_TOOLING = "contract.openapi_tooling"
    PROTOBUF_DECLARATIONS = "contract.protobuf_declarations"
    JSON_VALIDATION = "contract.json_validation"
    CONTROLLER_LAYERING = "contract.controller_layering"
    CI_DECLARATIONS = "infra.ci_declarations"
    GATEWAY_DECLARATIONS = "infra.gateway_declarations"
    HEALTH_DECLARATIONS = "infra.health_declarations"
    SERVICE_SIZE = "infra.service_size"
    OBSERVABILITY_DECLARATIONS = "infra.observability_declarations"
    ESB_USAGE = "graph.esb_usage"
    TOO_MANY_STANDARDS = "infra.too_many_standards"
    WRONG_CUTS = "infra.wrong_cuts"
    SERVICE_INTIMACY = "infra.service_intimacy"
    MANUAL_CONFIGURATION = "infra.manual_configuration"
    MULTIPLE_INSTANCES_PER_HOST = "infra.multiple_instances_per_host"
    NO_HEALTH_CHECK = "infra.no_health_check"
    LOCAL_LOGGING = "infra.local_logging"
    INSUFFICIENT_MONITORING = "infra.insufficient_monitoring"
    TIMEOUTS = "infra.timeouts"
    MICROSERVICE_GREEDY = "infra.microservice_greedy"


class EnergyCheckId(StrEnum):
    OPERATION_DELTAS = "energy.operation_deltas"


_SUPPORTING = frozenset(
    {
        LogicalCheckId.OPENAPI_TOOLING,
        LogicalCheckId.PROTOBUF_DECLARATIONS,
        LogicalCheckId.JSON_VALIDATION,
        LogicalCheckId.CONTROLLER_LAYERING,
        LogicalCheckId.CI_DECLARATIONS,
        LogicalCheckId.GATEWAY_DECLARATIONS,
        LogicalCheckId.HEALTH_DECLARATIONS,
        LogicalCheckId.SERVICE_SIZE,
        LogicalCheckId.OBSERVABILITY_DECLARATIONS,
        LogicalCheckId.ESB_USAGE,
        LogicalCheckId.TOO_MANY_STANDARDS,
        LogicalCheckId.WRONG_CUTS,
        LogicalCheckId.SERVICE_INTIMACY,
        LogicalCheckId.MANUAL_CONFIGURATION,
        LogicalCheckId.MULTIPLE_INSTANCES_PER_HOST,
        LogicalCheckId.NO_HEALTH_CHECK,
        LogicalCheckId.LOCAL_LOGGING,
        LogicalCheckId.INSUFFICIENT_MONITORING,
        LogicalCheckId.TIMEOUTS,
        LogicalCheckId.MICROSERVICE_GREEDY,
    }
)
_CORE = frozenset(LogicalCheckId) - _SUPPORTING


def required_check_ids(scope: LogicalScope) -> frozenset[LogicalCheckId]:
    """The declared scope determines expected checks, never the supplied results."""
    if scope is LogicalScope.MICROSERVICE_CORE:
        return _CORE
    if scope is LogicalScope.CORE_AND_SUPPORTING_CHECKS:
        return frozenset(LogicalCheckId)
    raise ValueError("Unsupported logical scope")
