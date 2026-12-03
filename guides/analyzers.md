# Analyzers and checks

MAZE reads source once, builds one application model, and runs every check on that model. It never
builds the target, runs its code or calls its endpoints.

| Tool | Used for |
| --- | --- |
| Semgrep | Source pattern matches |
| JavaParser | Java declarations, calls and types |
| Code2DFD | Architecture relationships |
| AutoOAS | API contracts derived from source |
| oasdiff, Buf | Contract comparison |

`make setup` installs the versions pinned in `toolchain.lock.json` and verifies their checksums.
Missing tools, malformed output and timeouts are reported as failures or incomplete analysis.

## Java and OpenAPI sources

- JavaParser resolves source in each service and in the project libraries it references. Remote
  dependencies, JARs and generated build output are not used.
- Declared OpenAPI documents and contracts derived from source stay separate. Compatibility checks
  prefer covered source contracts; drift checks compare them with the documents.
- `--baseline` supplies contracts for evolution checks. A missing baseline is reported.
- Unresolved types, routes and serializer behavior are coverage gaps, not successful checks.

## Checks

The [check inventory](../orchestrator/core/analysis/checks.py) has 13 core and 20 supporting
checks. Reports explain every skipped check.

| Check | Evidence | Limits |
| --- | --- | --- |
| `infra.ci_declarations` | GitHub workflows, root GitLab CI and `Jenkinsfile` | Scripts and external includes are not run or followed |
| `infra.gateway_declarations` | Nginx, Spring Gateway, Zuul and Ingress declarations | A missing gateway is only a review hint |
| `infra.health_declarations` | Compose and Docker health checks, Kubernetes probes | Nothing is executed; sidecar probes do not count for the application |
| `infra.service_size` | Java production code lines and file counts | Needs at least two measurable services |

Service size excludes test, vendored and known generated code, and needs sources under
`src/main/java`. Every application service must be measurable, or none is classified. A large-service candidate has at least 1,000 lines and more than 39% of measured lines. A
small-service candidate is strictly below half the average, rounded down, for both lines and files;
recognized infrastructure servers are excluded. The labels are inspired by MARS, but
the metric differs, so the counts are not interchangeable.

## REST and gRPC comparison

- **REST:** RestTemplate, OpenFeign, injected Quarkus REST clients, and Spring RestClient and
  WebClient chains with literal URLs or identifiable templates.
- **Spring HTTP Service Interfaces:** supported with explicit `@ImportHttpServices` registrations
  and a configured base URL, or a visible `HttpServiceProxyFactory` bound to a known client.
- **gRPC:** calls from qualified Java Quarkus clients are compared with the local provider.
- **Client resilience:** warns only when both a timeout and a circuit breaker are proven absent.

Runtime URL overrides, custom builders, package scanning and inherited HTTP Service mappings are
coverage gaps. JSON-body warnings do not account for manual validation code.

## Input files

Legacy ISO-8859-1 `.properties` files are supported. Recognized binary documents, keystores,
database dumps and archives are skipped. Files an analyzer cannot read are failures. Other
undecodable files and Swagger 2 documents are coverage gaps.

Each checkout is limited to 100,000 input files and 512 MiB of captured bytes. A file over
16 MiB fails the scan when it is an analyzer input. Oversized non-analyzed assets count toward
the file limit and are excluded from captured bytes with a coverage gap. Capture fails if the
file-count or total-byte limit is exceeded. Recursive YAML aliases and alias expansions over
100,000 nodes fail the scan.

## Labeled evaluation

```bash
uv run --locked --no-sync python -m orchestrator.evaluation \
  --manifest tests/fixtures/labeled/cross-service/manifest.json \
  --output /tmp/maze-cross-service.json
```

The output must be outside the dataset. This example writes the report and exits with status 1
because some cases are unscored. The command also fails when findings, coverage or topology
differ from the labels. Analyzer failures are incomplete cases, and partial coverage suppresses
aggregate precision and recall. These handwritten cases are regression tests; they do not
measure accuracy on real projects.
