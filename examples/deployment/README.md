# Explicit deployment evidence

Use a separate, reviewed source-local JSON manifest for each deployment. MAZE
does not infer the active environment from the analyst's shell, read secrets, or
interpret arbitrary Compose/Helm templates. Input values stay in memory;
preparation/report artifacts retain identities, profiles and resolution reasons.
Keep credentials out of these manifests.

```sh
uv run python -m orchestrator.pipeline run \
  --target /path/to/services \
  --deployment-context /path/to/services/maze-deployment-compose.json \
  --code2dfd \
  --generate-openapi /path/to/services/maze-autooas.json \
  --contract-source generated --output reports/compose
```

Both `prepare` and `run` accept `--deployment-context`. `analyze` loads and
verifies the same selection from its prepared bundle. Commands without the flag
retain default configuration behavior. Context-sensitive artifacts use preparation
schema 25; regenerate older artifacts. Output must be outside the target.

This example uses hypothetical service roots; replace the paths and values with
reviewed evidence from your checkout:

```json
{
  "schema_version": 1,
  "name": "compose-prod",
  "sources": ["docker-compose.yml"],
  "services": [
    {
      "root": "orders",
      "framework": "quarkus",
      "profile": "prod",
      "config_files": ["orders/src/main/resources/application.properties"],
      "environment": {
        "CATALOG_URL": "http://catalog:8080/api",
        "OPTIONAL_PEER_URL": null
      }
    },
    {
      "root": "catalog",
      "framework": "spring",
      "profile": "prod",
      "config_files": ["catalog/src/main/resources/application.yaml"],
      "environment": {}
    }
  ],
  "routes": [
    {"prefix": "http://gateway/api/catalog", "destination": "catalog"},
    {"prefix": "https://api.example.com", "destination": null}
  ]
}
```

Environment strings supply values; an empty string is still a supplied value.
`null` declares that variable absent, permitting a `${NAME:default}` fallback.
Omitting a referenced variable means unknown and blocks the fallback. Source
property references can resolve from selected configuration. Expansion is bounded;
cycles and conflicting values remain unresolved. No environment value is printed
in destination evidence. Persisted operation paths still describe contract routes.

Select one literal profile and the configuration files that belong to each service.
Supported local tiers are base `application` files, matching Quarkus `%profile`
properties / simple Spring YAML `on-profile` documents, and matching
`application-profile` files. Reviewed environment overrides apply last. Duplicate
YAML keys are rejected; conflicting properties are unknown. Unsupported imports,
profile expressions, parents, continuations and alternate configuration sources
block client resolution. This is a bounded static model of configuration, not a
complete replacement for either framework's configuration engine.

Both Quarkus `quarkus.rest-client.*.{url,uri}` and `*/mp-rest/{url,uri}` keys are
recognized. Literal config keys and FQNs are supported. Competing URL/URI forms
with different values remain ambiguous. A Quarkus config key alone is not a URL
binding when explicit deployment evidence is selected. Provider-generation
framework/profile/context-path selections must agree with the context.

Routes match scheme, host, effective port and a path-prefix boundary. Internal
destinations name selected service roots, not arbitrary aliases. Schema-1 routes
preserve paths and remain supported. Overlapping routes with different destinations are ambiguous; an
unmatched path on a reviewed gateway remains unknown. A null route destination
explicitly marks the configured destination external. It does not infer contract
ownership from a host or Kubernetes service name.

For an external API or serverless function, use `"schema_version": 2` and explicitly
bind its provider contract. For example, a route inside the manifest's `routes` list:

```json
{
  "prefix": "http://gateway/api/v1/riot",
  "destination": null,
  "contract": {"file": "contracts/player-function.json"},
  "rewrites": [{"kind": "add_prefix", "value": "/getFilledPlayer"}]
}
```

The file must be an existing source-local OpenAPI 3.x JSON/YAML document. It is
fingerprinted, loaded through the existing contract repository and retained in the
prepared bundle with its source path. No remote contract fetching occurs.

If the external deployment implements a selected service's source, replace the
contract with `{"service": "detail_filling_service"}` (a selected **root**). MAZE
reuses that service's generated or declared contract according to the normal
`--contract-source` selection. This mapping asserts contract ownership; MAZE does
not independently verify the remote version. An external contract binding never
creates an internal topology edge. An internal route may bind only its own service.

`rewrites` is an ordered list of at most ten literal `add_prefix` or `strip_prefix`
steps. They apply to the complete public request path before OpenAPI matching;
they do not change the contract itself. `add_prefix` concatenates the supplied
prefix and path, matching [Traefik AddPrefix](https://doc.traefik.io/traefik/reference/routing-configuration/http/middlewares/addprefix/).
`strip_prefix` removes one matching literal prefix and restores a leading slash
for a nonempty result, following the path operation in
[Traefik StripPrefix](https://github.com/traefik/traefik/blob/v3.6.0/pkg/middlewares/stripprefix/strip_prefix.go).
Unmatched strips, empty final paths, encoded/normalized paths, unsupported rewrite
kinds and conflicting matching routes retain explicit coverage gaps. Header
transformations, regex rules, middleware chains and Helm template interpretation
are not modeled. Findings retain both the public request and provider comparison
path, the contract source and reviewed binding provenance. Configured URL values
are not serialized.

Routes without a contract remain external and unchecked against a provider;
known rewrites still retain the provider path with a missing-contract reason.
For ScrimFinder's Helm configuration, adding `/getFilledPlayer` does **not** strip
`/api/v1/riot`: the provider path is `/getFilledPlayer/api/v1/riot/...`.
Supply the function's actual contract rather than assuming the disabled local Java
service implements that deployment.

With Code2DFD, MAZE passes a temporary, URL-free binding input containing the
context fingerprint, selected service roots, source-owned annotation-block
locations, destination roots/classifications and reasons. The fork retains its
original extraction/classification engine and replaces default HTTP heuristics
for selected service nodes with these bindings. Other HTTP mechanisms in those
nodes have explicit coverage limits; native MAZE call extraction is retained.
The adapter validates ownership, source locations, fingerprint and agreement with
the shared bindings. Without a context, the existing fork extraction remains in use.

All selected manifest/config/deployment files are fingerprinted; changed inputs
require preparation again. Relocation to identical source is supported. Reports
identify the selected context, and the gate rejects mixed context identities.
Client declarations describe possible dependencies, not invocation reachability.
External classifications describe configured destinations, not executed requests.
Security and energy remain `NOT_IMPLEMENTED`, with null metrics.

Framework references: [Quarkus configuration](https://quarkus.io/guides/config-reference),
[Quarkus REST clients](https://quarkus.io/guides/rest-client), and
[Spring external configuration](https://docs.spring.io/spring-boot/3.5/reference/features/external-config.html).
