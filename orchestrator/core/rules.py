"""Canonical finding identities and human guidance, independent of gate check IDs."""

import re
from dataclasses import dataclass
from enum import StrEnum


class RuleId(StrEnum):
    REST_PORT = "maze:rest-listener-port-compatible"
    REST_ROUTE = "maze:rest-route-declared"
    REST_METHOD = "maze:rest-method-declared"
    REST_REQUEST = "maze:rest-request-compatible"
    REST_RESPONSE = "maze:rest-response-compatible"
    REST_QUERY = "maze:rest-query-parameters-compatible"
    REST_HEADER = "maze:rest-header-parameters-compatible"
    PROVIDER_DRIFT = "maze:provider-contract-matches-source"
    PROVIDER_RESPONSE = "maze:provider-response-declaration-documented"
    GRPC_COMPATIBILITY = "maze:grpc-schema-compatible"
    GRPC_SERVICE = "maze:grpc-service-retained"
    GRPC_METHOD = "maze:grpc-method-retained"
    HARDCODED_ENDPOINT = "maze:endpoints-configurable"
    SHARED_DATABASE = "maze:database-owned-by-service"
    SHARED_LIBRARY = "maze:shared-library-coupling"
    CYCLE = "maze:service-dependencies-acyclic"
    CHAIN = "maze:dependency-chain-length"
    CHAIN_BUDGET = "maze:dependency-chain-search-complete"
    FAN_IN = "maze:service-fan-in"
    FAN_OUT = "maze:service-fan-out"
    LOOP_CALL = "maze:remote-calls-outside-loops"
    API_VERSIONING = "maze:api-version-routing"
    OPENAPI_COMPATIBILITY = "maze:openapi-schema-compatible"
    OPENAPI_TOOLING = "maze:openapi-tooling-declared"
    CI_DECLARATION = "maze:ci-declaration-review"
    GATEWAY_DECLARATION = "maze:gateway-declaration-review"
    HEALTH_DECLARATION = "maze:health-declaration-review"
    SERVICE_SIZE = "maze:service-size-review"
    OBSERVABILITY_DECLARATION = "maze:observability-declaration"
    ESB_USAGE = "maze:esb-usage-review"
    TOO_MANY_STANDARDS = "maze:too-many-standards-review"
    WRONG_CUTS = "maze:wrong-cuts-review"
    SERVICE_INTIMACY = "maze:service-intimacy-review"
    MANUAL_CONFIGURATION = "maze:manual-configuration-review"
    MULTIPLE_INSTANCES_PER_HOST = "maze:multiple-instances-per-host-review"
    NO_HEALTH_CHECK = "maze:no-health-check-review"
    LOCAL_LOGGING = "maze:local-logging-review"
    INSUFFICIENT_MONITORING = "maze:insufficient-monitoring-review"
    TIMEOUTS = "maze:timeouts-review"
    MICROSERVICE_GREEDY = "maze:microservice-greedy-review"
    OPERATION_WORK_DELTA = "maze:operation-work-delta"
    PROTO_SYNTAX = "maze:protobuf-syntax-declared"
    PROTO_PACKAGE = "maze:protobuf-package-declared"
    PROTO_JAVA_PACKAGE = "maze:protobuf-java-package-declared"
    JSON_VALIDATION = "maze:json-body-validation-declared"
    CONTROLLER_LAYERING = "maze:controller-layering"
    MICROFRESHENER_DATABASE = "maze:microfreshener-database-owned-by-service"
    MICROFRESHENER_WOBBLY = "maze:microfreshener-client-resilience"


@dataclass(frozen=True, slots=True)
class RuleDefinition:
    title: str
    help: str
    priority: int


RULES: dict[str, RuleDefinition] = {
    RuleId.OPERATION_WORK_DELTA: RuleDefinition(
        "Per-request work change should be reviewed",
        "Review whether the added requests, data accesses or statements on this path are needed.",
        40,
    ),
    RuleId.NO_HEALTH_CHECK: RuleDefinition(
        "Service health checking should be reviewed",
        "Review how the service's health is checked; an external platform probe may exist.",
        40,
    ),
    RuleId.LOCAL_LOGGING: RuleDefinition(
        "Log aggregation should be reviewed",
        "Review where the service's logs go; platform log collection may exist outside the repository.",
        40,
    ),
    RuleId.INSUFFICIENT_MONITORING: RuleDefinition(
        "Service monitoring should be reviewed",
        "Review how the service's metrics or traces are collected; agents may be attached outside the build.",
        40,
    ),
    RuleId.TIMEOUTS: RuleDefinition(
        "Fixed timeout values should be reviewed",
        "Review whether fixed timeouts are tuned and bounded by a circuit breaker or fallback.",
        40,
    ),
    RuleId.MICROSERVICE_GREEDY: RuleDefinition(
        "Undersized service should be reviewed",
        "Review whether this small service could be merged into a related one.",
        40,
    ),
    RuleId.ESB_USAGE: RuleDefinition(
        "Possible ESB-style hub should be reviewed",
        "Review whether this service relays calls for nearly all others; source edges do not show runtime traffic.",
        40,
    ),
    RuleId.TOO_MANY_STANDARDS: RuleDefinition(
        "Framework diversity within a layer should be reviewed",
        "Review whether the standards in this layer are intentional; recognized dependencies only.",
        40,
    ),
    RuleId.WRONG_CUTS: RuleDefinition(
        "Service decomposition by technical layer should be reviewed",
        "Review whether the service was split by layer rather than by business capability.",
        40,
    ),
    RuleId.SERVICE_INTIMACY: RuleDefinition(
        "Access to another service's database should be reviewed",
        "Review why the service reads a shared database besides its own; ownership is inferred from datasources.",
        40,
    ),
    RuleId.MANUAL_CONFIGURATION: RuleDefinition(
        "Configuration management should be reviewed",
        "Review how configuration reaches this service; an external tool may manage it.",
        40,
    ),
    RuleId.MULTIPLE_INSTANCES_PER_HOST: RuleDefinition(
        "Per-service deployment declarations should be reviewed",
        "Review how services are packaged and deployed; external deployment may exist.",
        40,
    ),
    RuleId.OBSERVABILITY_DECLARATION: RuleDefinition(
        "Local observability declaration",
        "Review the captured logging or scrape declaration. Runtime logging, collection and monitoring remain unverified.",
        50,
    ),
    RuleId.SERVICE_SIZE: RuleDefinition(
        "Relative service size should be reviewed",
        "Review owned Java measurement and population; MARS-inspired candidates do not establish architectural defects.",
        40,
    ),
    RuleId.HEALTH_DECLARATION: RuleDefinition(
        "Deployment health declarations should be reviewed",
        "Review the selected container's probe purpose and disabled checks; declarations do not prove runtime health.",
        40,
    ),
    RuleId.CI_DECLARATION: RuleDefinition(
        "Local CI declarations should be reviewed",
        "Check external pipeline ownership; declaration presence does not prove hosted success.",
        40,
    ),
    RuleId.GATEWAY_DECLARATION: RuleDefinition(
        "Local gateway declarations should be reviewed",
        "Check intended routing and external gateways; a gateway is not mandatory.",
        40,
    ),
    RuleId.REST_PORT: RuleDefinition(
        "Deployment routes should target the configured provider listener",
        "Compare the selected Service target port with the owned provider listener and its override witnesses.",
        10,
    ),
    RuleId.REST_ROUTE: RuleDefinition(
        "REST calls should target declared routes",
        "Compare the consumer path with the producer API and any gateway rewrites.",
        10,
    ),
    RuleId.REST_METHOD: RuleDefinition(
        "REST calls should use declared HTTP methods",
        "Compare the consumer HTTP method with the producer operation.",
        10,
    ),
    RuleId.REST_REQUEST: RuleDefinition(
        "REST requests should match producer expectations",
        "Compare the consumer payload with the producer schema and any serialization adapters.",
        10,
    ),
    RuleId.REST_RESPONSE: RuleDefinition(
        "REST responses should match consumer expectations",
        "Compare the producer response with the consumer type, including status, media type and adapters.",
        10,
    ),
    RuleId.REST_QUERY: RuleDefinition(
        "REST calls should supply required query parameters",
        "Check the call and any interceptor for the required query parameter.",
        10,
    ),
    RuleId.REST_HEADER: RuleDefinition(
        "REST calls should supply required headers",
        "Check the call and any interceptor for the required header.",
        10,
    ),
    RuleId.PROVIDER_DRIFT: RuleDefinition(
        "Provider contracts should match source declarations",
        "Compare declared and generated provider schemas before changing the published contract.",
        15,
    ),
    RuleId.PROVIDER_RESPONSE: RuleDefinition(
        "Provider response declarations should match documented scalar schemas",
        "Review the method, profile and JSON declaration; runtime serializer behavior is not established.",
        15,
    ),
    RuleId.GRPC_COMPATIBILITY: RuleDefinition(
        "Replicated gRPC schemas should remain compatible",
        "Compare both schemas and generated types; client/server roles are unresolved.",
        10,
    ),
    RuleId.GRPC_SERVICE: RuleDefinition(
        "Updated gRPC contracts should retain RPC services",
        "Check baseline consumers and the intended deprecation or migration plan.",
        10,
    ),
    RuleId.GRPC_METHOD: RuleDefinition(
        "Updated gRPC contracts should retain RPC methods",
        "Review the qualified method and consumer migration; availability is separate from wire encoding.",
        10,
    ),
    RuleId.HARDCODED_ENDPOINT: RuleDefinition(
        "Service endpoints should be configurable",
        "Check whether the literal is environment-specific or an intentional stable address.",
        30,
    ),
    RuleId.SHARED_DATABASE: RuleDefinition(
        "Databases should be owned by individual services",
        "Review shared schema ownership and coupling; references do not prove active runtime connections.",
        20,
    ),
    RuleId.SHARED_LIBRARY: RuleDefinition(
        "Shared libraries should not couple service responsibilities",
        "Review the artifact and its consumers; modules may be libraries rather than services.",
        30,
    ),
    RuleId.CYCLE: RuleDefinition(
        "Service dependencies should be acyclic",
        "Review the dependency path and responsibilities; a static cycle does not prove runtime deadlock.",
        20,
    ),
    RuleId.CHAIN: RuleDefinition(
        "Service dependency chains should remain bounded",
        "Review the witness path; static dependencies do not establish execution order or latency.",
        30,
    ),
    RuleId.CHAIN_BUDGET: RuleDefinition(
        "Dependency chain searches should report complete coverage",
        "Review the recorded coverage limit; additional dependency paths may exist.",
        20,
    ),
    RuleId.FAN_IN: RuleDefinition(
        "Service fan-in should remain bounded",
        "Review incoming peers and responsibilities; high degree does not prove a runtime bottleneck.",
        30,
    ),
    RuleId.FAN_OUT: RuleDefinition(
        "Service fan-out should remain bounded",
        "Review outgoing peers and responsibilities; high degree does not prove a runtime bottleneck.",
        30,
    ),
    RuleId.LOOP_CALL: RuleDefinition(
        "Remote calls should avoid repeated requests in loops",
        "Review batching; iteration count and runtime call frequency are unknown.",
        30,
    ),
    RuleId.API_VERSIONING: RuleDefinition(
        "API routes should declare a versioning strategy",
        "Check URI, header, media-type or gateway versioning against the intended policy.",
        30,
    ),
    RuleId.OPENAPI_COMPATIBILITY: RuleDefinition(
        "OpenAPI schemas should remain compatible",
        "Compare the directional request/response schemas and affected consumers.",
        10,
    ),
    RuleId.OPENAPI_TOOLING: RuleDefinition(
        "Web modules should declare OpenAPI tooling",
        "Inspect inherited dependencies and supplied contracts before adding tooling.",
        40,
    ),
    RuleId.PROTO_SYNTAX: RuleDefinition(
        "Protobuf files should declare syntax or edition",
        "Review the intended protobuf syntax or edition; this is declaration hygiene.",
        40,
    ),
    RuleId.PROTO_PACKAGE: RuleDefinition(
        "Protobuf files should declare a package",
        "Review the intended protobuf namespace; this is declaration hygiene.",
        40,
    ),
    RuleId.PROTO_JAVA_PACKAGE: RuleDefinition(
        "Java protobuf generation should declare a package",
        "Review the java_package option and intended generated namespace.",
        40,
    ),
    RuleId.JSON_VALIDATION: RuleDefinition(
        "JSON bodies should declare cascaded validation",
        "Check annotations, constraints and custom validation; annotations alone do not prove complete validation.",
        40,
    ),
    RuleId.CONTROLLER_LAYERING: RuleDefinition(
        "Controllers should respect the intended persistence layering",
        "Review repository fields and intended layering; direct access may be deliberate.",
        40,
    ),
    RuleId.MICROFRESHENER_DATABASE: RuleDefinition(
        "Databases should be owned by individual services",
        "Review the upstream shared-persistency evidence and shared schema ownership.",
        20,
    ),
    RuleId.MICROFRESHENER_WOBBLY: RuleDefinition(
        "Direct client operations should declare resilience protection",
        "Review the operation and declared resilience settings; runtime resilience is not established.",
        30,
    ),
}


_EXTERNAL_TITLES = {
    "maze:buf-field-wire-json-compatible-type": "Protobuf field types should remain wire and JSON compatible",
    "maze:buf-field-same-name": "Protobuf field names should remain compatible",
    "maze:buf-field-no-delete-unless-name-reserved": "Deleted protobuf field names should be reserved",
    "maze:buf-field-no-delete-unless-number-reserved": "Deleted protobuf field numbers should be reserved",
    "maze:buf-rpc-same-client-streaming": "RPC client streaming should remain compatible",
    "maze:buf-rpc-same-server-streaming": "RPC server streaming should remain compatible",
    "maze:oasdiff-api-path-removed-without-deprecation": "API paths should be deprecated before removal",
    "maze:oasdiff-api-operation-removed-without-deprecation": "API operations should be deprecated before removal",
    "maze:oasdiff-request-property-became-required": "API changes should preserve optional request fields",
    "maze:oasdiff-request-property-enum-value-removed": "API requests should retain accepted enum values",
    "maze:oasdiff-response-property-enum-value-added": "API responses should preserve consumer enum expectations",
}


def external_rule_id(tool: str, key: str) -> str:
    """Normalize scanner-owned keys at their adapter boundary, never legacy artifacts."""
    if tool not in {"buf", "oasdiff", "semgrep"} or not re.fullmatch(
        r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*", key
    ):
        raise ValueError("Invalid external rule identity")
    return f"maze:{tool}-{key.lower().replace('_', '-')}"


def rule_definition(rule_id: str) -> RuleDefinition:
    if rule_id in RULES:
        return RULES[rule_id]
    if rule_id.startswith("maze:buf-"):
        key = rule_id.removeprefix("maze:buf-")
        return RuleDefinition(
            _EXTERNAL_TITLES.get(
                rule_id, f"Protobuf schemas should satisfy the '{key}' compatibility rule"
            ),
            "Compare the affected protobuf declarations and the intended wire/JSON migration policy.",
            10,
        )
    if rule_id.startswith("maze:oasdiff-"):
        key = rule_id.removeprefix("maze:oasdiff-")
        return RuleDefinition(
            _EXTERNAL_TITLES.get(
                rule_id, f"API changes should satisfy the '{key}' compatibility rule"
            ),
            "Compare baseline and current contracts, affected consumers and the deprecation plan.",
            10,
        )
    return RuleDefinition(
        "", "Inspect the reported evidence and rule in the application context.", 1000
    )


def is_rule_id(value: object) -> bool:
    return (
        isinstance(value, str) and re.fullmatch(r"maze:[a-z0-9]+(?:-[a-z0-9]+)*", value) is not None
    )
