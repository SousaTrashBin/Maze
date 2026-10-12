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
the existing REST consumer compatibility and OpenAPI schema comparisons. They
do not implement independent provider/spec drift detection ([issue #59](https://github.com/SousaTrashBin/Maze/issues/59)),
method-body constraints or runtime serialization guarantees. Standard supplied
OpenAPI files, model readers and filters are disabled in the isolated scanner.
Target dependency JARs never enter its Java classpath. Runtime registration,
custom serializers, profiles, enum values and unverified source/bytecode linkage
retain explicit coverage limits; strict coverage does not treat these as complete.

