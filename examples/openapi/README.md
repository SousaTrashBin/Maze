# Offline provider OpenAPI generation

MAZE can generate annotation-derived OpenAPI for Spring MVC and Quarkus JAX-RS
using checksum-pinned SmallRye OpenAPI 4.3.5 and Jandex. It indexes compiled
classes and local dependency JARs without loading target classes, starting the
application or requesting `/v3/api-docs` or `/q/openapi`.

Run `make setup` to install the analyzer. Prepare the application's classes with
a reviewed compilation step first. MAZE does not invoke Maven/Gradle lifecycles,
application tests, annotation processors or compilation for this initial adapter.
Build/code generation is allowed by zero-execution; selecting and recording safe
framework-specific build preparation remains a separate implementation step.

Copy [maze-generation.json](maze-generation.json) into the application checkout
and adjust service names, class directories and paths. Service keys are MAZE's
discovered IDs (usually repository-relative roots, or `.` for one root service).
Class directories/JARs must belong to that service; dependency JARs can be shared
inside the checkout. Dependencies are indexed for type evidence, and their own
endpoint classes are excluded from route scanning. Inputs must be local and
unambiguous. Duplicate class definitions, multi-release JARs, missing/empty inputs,
scanner failures and schemas with no recognized operations fail closed.

`context_path` explicitly states the deployment prefix, such as `/` or `/api`.
For Spring include the intended servlet/context prefix; for Quarkus include the
intended HTTP/REST root. Do not include a JAX-RS `@ApplicationPath` twice. MAZE does
not infer active profiles, environment substitutions or deployment prefixes here.
`preparation` describes the compilation you performed; it is provenance supplied
by the caller, not verified proof that the classes match current source.

```bash
uv run --locked python -m orchestrator.pipeline prepare \
  --target /path/to/application \
  --generate-openapi /path/to/application/maze-generation.json \
  --contract-source generated --output /tmp/maze-prepared

uv run --locked python -m orchestrator.pipeline analyze \
  --target /path/to/application --prepared /tmp/maze-prepared \
  --pillar logical --output /tmp/maze-logical
```

The same generation options work with `run`. Defaults retain an existing declared
contract and use generated evidence when no declared contract exists for that
service. `--contract-source generated` explicitly prefers generated evidence for
the selected services. Other services retain their declared contracts. Baselines
continue to use their supplied contracts; comparing a generated candidate to a
declared baseline is schema comparison between those evidence sources, not proof
of declared-contract evolution or runtime behavior.

Declared and generated contracts are retained separately. Generated schemas feed
the existing REST consumer compatibility and OpenAPI schema comparisons. MAZE separately checks supported positive AutoOAS operations missing from declared contracts; SmallRye drift abstains without established source/bytecode correspondence. Schema/serialization drift, method-body constraints and runtime guarantees remain unimplemented. Standard supplied
OpenAPI files, model readers and filters are disabled in the isolated scanner.
Target dependency JARs never enter its Java classpath. Runtime registration,
custom serializers, profiles, enum values and unverified source/bytecode linkage
retain explicit coverage limits; strict coverage does not treat these as complete.

## Source-only AutoOAS generation

The pinned [AutoOAS fork](https://github.com/SousaTrashBin/AutoOAS/tree/2c881a508037779d3e1f420662e89d9491a64637)
reuses its source analysis for Spring MVC and Jakarta-based Quarkus. Choose
`"generator": "autooas"` instead of the default `"smallrye"`; different services
can select different generators in the same manifest. Copy
[maze-autooas.json](maze-autooas.json) into the application checkout, adjust its
service IDs/source paths, and pass it with the same `--generate-openapi` commands
above. Source-only generation needs no target compilation or dependency JARs.

`sources` lists explicit source-relative Java files/directories belonging to that
service. Every parsed file and selected input root are verified; source changes,
cross-service ownership, malformed inputs, missing coverage or an empty recovery
cannot silently yield a successful extraction. The engine runs on an isolated
snapshot and never invokes target Maven/Gradle scripts or loads target classes.
MAZE's setup uses JDK 21+ to compile the analyzer itself with checksum-locked JARs;
the static stage performs no target build, annotation processing or endpoint calls.

`profile` selects one positive profile name (default: `default`); MAZE does not
infer it from runtime configuration. The fork supports simple class-level Spring
`@Profile` names and Quarkus `@IfBuildProfile` / `@UnlessBuildProfile` values.
Expressions, method/bean conditions, compound Quarkus profile conditions and
property/custom bean conditions fail as unsupported. Runtime registration remains
unknown even when those literal declarations are supported.

For AutoOAS, `context_path` is the explicit deployment prefix. The engine retains
source-derived JAX-RS `@ApplicationPath` and joins it: a deployment prefix `/edge`
and application path `/v1` produce the server prefix `/edge/v1`. Do not include
that application path again in the manifest. Quarkus `Uni<T>` and typed
`RestResponse<T>` bodies are unwrapped; complete status/header behavior and
streaming response shapes are not inferred. Registered MicroProfile REST-client
interfaces do not become provider endpoints.

Source-only/no-classpath extraction retains explicit coverage for external types,
custom serialization and runtime behavior. Nested DTO/collection schemas can be
recovered. MAZE now compares bounded nested concrete DTOs and resolved arrays/List/Set
under a supported default Jackson dependency model; arbitrary generic DTO classes,
maps, wildcards, beans and inheritance remain unsupported. Declared/generated schemas remain distinct. MAZE compares supported positive operation inventories; schema/serialization drift and complete provider agreement remain pending. The fork retains the upstream
license, third-party notices and [academic citation](https://github.com/MSA-API-Management/AutoOAS#academic-use).

# Prepared artifacts and formats

Preparation schema 22 defaults to a directory:

```text
prepared/
  manifest.json
  services.json
  http.json
  topology.json
  architecture.json
  contracts.json
  protobuf.json
  maven.json
  java.json
  scans.json
  openapi/<service-id-sha256>.json
```

`manifest.json` records source, baseline, rules and toolchain identities and the
path/checksum of every module and standalone generated OpenAPI file. OpenAPI
filenames use hashes to handle arbitrary service IDs; the manifest maps names to
files. Writes publish a complete staged directory and refuse to overwrite an
existing bundle. Loading verifies inventories, checksums and typed provenance
before analysis, including after relocation. Modules retain whole-repository
context; they are domains of facts, rather than independent per-service scans.
The complete preparation fingerprint in pillar reports also binds contract
selection and generated inputs; the gate rejects mixed preparations. Checksums
provide consistency, not authenticity or independent proof of extraction accuracy.

Choose an output ending in `.json` for an explicit single-file compatibility
export. Older preparation schemas must be regenerated. Pillar reports remain
separate logical/security/energy files; the existing unified gate export remains
a compatibility summary. Security and energy still use `NOT_IMPLEMENTED` and
null metrics.

JSON is the default for machine-generated facts: it preserves JSON types, has
simple cross-language parsers, and canonical serialization is straightforward for
fingerprints. YAML is convenient for hand-authored configuration/specifications
and supports comments, but adds implicit typing, tags and aliases that generated
evidence does not need. MAZE continues accepting declared OpenAPI in JSON or YAML;
this first generation-input manifest uses JSON. JSON Schema could formalize the
wire contracts independently of serialization. JSON Lines would suit streamed
findings; SQLite would suit indexed local queries; Parquet would suit large
benchmark tables. None needs to replace these modest, portable fact modules yet.

Upstream: [SmallRye builder](https://github.com/smallrye/smallrye-open-api/blob/4.3.5/core/src/main/java/io/smallrye/openapi/api/SmallRyeOpenAPI.java),
[Spring scanner](https://github.com/smallrye/smallrye-open-api/tree/4.3.5/extension-spring),
[JAX-RS scanner](https://github.com/smallrye/smallrye-open-api/tree/4.3.5/extension-jaxrs).

## Directional consumer wire comparison

Public fields and record components support qualified `JsonProperty` names/access
and literal `JsonIgnore` true/false. Consumer requests use serializable fields;
consumer responses use deserializable fields. Producer read-only properties are
excluded from request requirements and write-only properties from responses.
Nested mismatches identify complete paths such as `items[].wire_count` and retain
call and field evidence. Requiredness is directional; value presence, nullability,
coercion, custom converters and runtime registration remain unknown.

Recognized Spring/Quarkus Jackson dependencies establish a bounded default model,
not an observed runtime serializer. JSON-B/competing dependencies, source mapper
customizations, profiled/excluded dependencies and serializer configuration retain
gaps. Comments and string/text-block examples do not create mapper evidence.
Preparation schema 22 preserves typed fields, resolved element types and selected
serializer evidence; reload rechecks dependency/source applicability without
rerunning analyzers. Older preparations must be regenerated.

The published AutoOAS revision `2c881a508037779d3e1f420662e89d9491a64637` is
checksum-pinned. It preserves read/write flags, honors `JsonIgnore(false)` and
extracts record components without synthetic properties. Regenerate artifacts
after installing the updated engine with `make setup`.
