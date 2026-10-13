# Cross-service static regression cases

These eighteen hand-authored cases exercise source extraction and logical validation.
Each contains two service roots, small framework source/configuration fragments and,
where relevant, an existing OpenAPI contract. Gradle files are discovery markers;
these are not buildable Spring Boot or Quarkus applications. The current regression
suite inspects them without compiling, starting or contacting them. This fixture
property does not prohibit compilation-based static analysis of buildable targets.

The [manifest](manifest.json) records each mutation, expected finding or coverage
gap, framework syntax and rationale. Labels describe the intentionally authored
static condition; they are not independently observed runtime ground truth.

| Cases | Static condition | Expected evidence |
| --- | --- | --- |
| Spring REST pair | Feign URL/server prefix, fixed empty query and scalar response; removed route mutation | One clean case; one missing-route error |
| Quarkus REST pair | Literal base URI and scalar response; additional object-valued 202 response | One clean case; one response mismatch |
| HTTP topology pair | Spring-to-Quarkus dependency; added reverse client edge | One clean case; one possible cycle |
| Database pair | Separate JDBC databases; changed Quarkus database to the Spring database | One clean case; one shared-database error |
| Kafka topology pair | Explicit matching broker/topic bindings; added reverse message binding | One clean case; one possible cycle |
| Unresolved destination | Missing Feign URL property | Binding, path and operation coverage gaps; no asserted route mismatch |
| Explicit JSON request pairs | Spring numeric bodies and Quarkus flat DTO fields, with incompatible producer types | Compatible shapes remain partially checked; mismatched types are errors |
| Required body | Quarkus declares no body for a producer requiring one | Missing-body error |
| Custom request serialization | Annotated DTO serialization policy | Coverage gap; no asserted field mismatch |
| Unresolved response | Unsupported generic response shape | Response-schema coverage gap; no asserted incompatibility |

Run from the repository root:

```bash
uv run --locked --no-sync python -m orchestrator.evaluation \
  --manifest tests/fixtures/labeled/cross-service/manifest.json \
  --output /tmp/maze-cross-service-evaluation.json
```

The expected aggregate is eight matched findings, zero false positives/negatives,
five clean cases and seven unevaluated cases, with zero missing/unexpected coverage
and zero scanner failures. Precision/recall are null because coverage is partial.
The CLI exits 1 for these intentional unresolved cases even when every label matches;
that exit does not mean a scanner failed. Inspect the separate report counts.

Each case is copied outside the repository's scanner-excluded test paths and uses a
fresh extraction cache. Reports retain source, manifest and detector fingerprints,
tool versions, timing, structured findings and coverage. Label schema 3 can select
stable rule IDs where available, independently of display messages. Output schema 2
also retains `actual_issues` for existing consumers. The four parent regression cases also use schema 3. Their gRPC cases use the
registered Buf checker, preserving both replica directions and binding uncertainty.

Matching these labels validates bounded regressions only. It does not establish
representative accuracy, framework completeness, dynamic correctness or energy
estimates. No benchmark repository or target application is changed by this run.
