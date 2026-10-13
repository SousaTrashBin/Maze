# Per-service Java dependency inputs

`prepare` and `run` accept `--java-dependencies /checkout/maze-java-dependencies.json`.
This is an explicit, offline input workflow. MAZE validates supplied JARs and adds
one `JarTypeSolver` per JAR to the existing JavaSymbolSolver. It never invokes
Maven, Gradle, application tests, target classes or endpoints. The original CLI and
pipeline calls without this option retain source-only analysis.

## Preparing inputs

Resolve each selected service's dependencies using its build tool, then copy the
selected artifacts into the analyzed checkout. For Maven, use the official
[pinned dependency goal](https://maven.apache.org/plugins/maven-dependency-plugin/build-classpath-mojo.html),
which lets Maven handle effective parents, properties, profiles, BOMs and transitives:

```bash
mvn --batch-mode --no-transfer-progress -f /checkout/orders/pom.xml \
  -Pprod org.apache.maven.plugins:maven-dependency-plugin:3.11.0:build-classpath \
  -DincludeScope=compile -Dmdep.outputFile=/tmp/orders-classpath.txt
```

This invokes a dependency goal directly, without an application lifecycle such as
`test`, `package` or `spring-boot:run`. Maven can retrieve artifacts and load build
extensions; choose a preparation environment appropriate for the selected project.
MAZE does not run or attest this command. A failed resolution must remain a failed
preparation or be explicitly labeled `partial` with its reason. Do not turn failure
into a successful empty classpath. Preserve the resolver's output order when staging
JARs; keep immutable versions, selected profiles, Maven/plugin versions and relevant
POMs/settings/lock/configuration inputs as provenance. Archive external build inputs
inside the checkout if they need verification on another machine. Record any
compilation or code generation separately in the preparation description.

`compile` scope includes Maven compile, provided and system dependencies; `runtime`
includes compile and runtime dependencies. These are the two accepted manifest scope
labels. Test-only dependencies are outside this production-analysis workflow. MAZE
records the scope and profiles as caller-supplied provenance, and does not independently
prove that the selected artifacts constitute the effective classpath. Profile selection
here does not select Spring/Quarkus deployment configuration. The lightweight Maven
reader still supplies declaration summaries for other checks, not effective resolution.

Explicit artifacts from Gradle or another build system can use this same manifest.
There is no automatic Maven/Gradle resolver, reactor build, AAR support or generated
source-root discovery in this increment. Shared libraries enter a service solver only
through that service's explicit JAR list. Module discovery remains a list of service
candidates; it does not establish deployment ownership or make every library a service.

## Manifest schema 1

All keys below are required. Use discovered service IDs as keys (including `.` for a
root service). Omitted services remain source-only. Every dependency needs its exact
SHA-256, a coordinate or other versioned artifact label, and a canonical path relative
to the checkout. The example checksum must be replaced with the real artifact hash:

```json
{
  "schema_version": 1,
  "services": {
    "orders": {
      "dependencies": [
        {
          "path": "dependency-inputs/orders/spring-web-6.2.11.jar",
          "sha256": "REPLACE_WITH_SHA256_OF_JAR_BYTES",
          "coordinate": "org.springframework:spring-web:6.2.11"
        }
      ],
      "resolution": {
        "state": "supplied",
        "scope": "compile",
        "profiles": ["prod"],
        "tool": "maven",
        "tool_version": "RECORD_THE_MAVEN_VERSION_USED",
        "plugin": "org.apache.maven.plugins:maven-dependency-plugin",
        "plugin_version": "3.11.0",
        "preparation": "Direct build-classpath goal; no application lifecycle, tests or startup",
        "detail": "Selected production compile classpath staged from Maven output",
        "build_inputs": ["orders/pom.xml", "pom.xml"]
      }
    }
  }
}
```

For an externally prepared library, record the actual tool/version and use `none`
for plugin fields when no plugin was used. `build_inputs` and `profiles` may be empty
lists when there are no supplied inputs/selections. Add all selected JARs, including
transitives needed for ancestor/type resolution; the example's single spring-web
entry illustrates the format and is not a complete Spring dependency set.

Calculate a checksum with Python (the standard library works on supported platforms):

```bash
python -c 'import hashlib,pathlib; print(hashlib.sha256(pathlib.Path("/checkout/dependency-inputs/orders/spring-web-6.2.11.jar").read_bytes()).hexdigest())'
uv run python -m orchestrator.pipeline prepare --target /checkout \
  --java-dependencies /checkout/maze-java-dependencies.json --output /tmp/prepared
uv run python -m orchestrator.pipeline analyze --target /checkout \
  --prepared /tmp/prepared --pillar logical --output /tmp/logical
```

`supplied` means validated artifact inputs, not verified complete effective resolution.
`partial` adds an explicit unsupported-source coverage reason to REST and topology,
keeps all service candidates conservatively affected, and blocks complete-coverage
policy. Missing, changed or malformed listed inputs fail preparation instead of
silently falling back. Unlisted dependencies leave applicable receiver/type checks
unknown. Source-only import-aware Spring fallback remains bounded; it does not prove
an arbitrary external hierarchy.

## Ordering, identity and portability

The solver order is JDK-only `ReflectionTypeSolver(true)`, sorted service-owned
`src/main/java` roots, then JARs in manifest order. Target JARs are analysis inputs,
never additions to MAZE's runtime classpath. Service source declarations shadow JAR
versions of those declarations. Duplicate source declarations and duplicate dependency
class names within a service are rejected, including identical class bytes; two
services may intentionally use different versions of the same class. Duplicate paths,
invalid archives/classes, symlinks/traversal, multi-release JARs and executable JARs
with embedded classes are rejected. Use ordinary dependency JARs, not a packaged
Spring Boot application JAR. Module descriptors do not establish JPMS semantics.

Schema 22 preparation includes a `java.json` module with typed per-service source
identities, source roots, ordered dependencies, SHA-256s, manifest/build-input hashes,
resolution context, JavaParser version and analyzer JVM version. The existing source/rule/toolchain and
complete preparation fingerprints bind these inputs to facts and pillar reports.
Source bytes, dependency bytes, selection/provenance or extraction code changes reject
saved facts or invalidate invocation caches. The helper retains original declaration
ownership, file/line and UTF-16 method-name columns. Cached REST/topology views verify
Java inputs too; they cannot hide a changed JAR behind previously prepared facts.

Copy the source checkout **including staged JARs and the manifest/build inputs** with
the prepared bundle. Relative references are rebound and every identity is rechecked
on load, including compatibility with the recorded analyzer JVM version; `.m2` absolute paths are never authoritative artifact identities. The bundle
does not embed dependency JARs or need the original Maven cache. Regenerate older
preparations. Hashes detect inconsistency, not authenticity or proof that a build
produced the supplied artifacts from the selected source.

## Remaining limits and evidence

Dependency-backed types and supported Spring ancestry can become provable. A proven
unrelated receiver with a matching method name is excluded; missing/partial ancestors
remain unknown. A known Spring ancestor is sufficient affirmative support even when
another branch is unresolved. This does not enumerate inherited Feign/Quarkus REST
operations, establish arbitrary generic DTO/bean/Jackson behavior, wiring, data flow or
runtime behavior. Bounded public-field/record Jackson and nested concrete wire
facts are supported separately. Existing coverage reasons for those capabilities remain.

This supplies classpath/type-resolution groundwork for [#37](https://github.com/SousaTrashBin/Maze/issues/37)
and portable dependency/provenance groundwork for [#50](https://github.com/SousaTrashBin/Maze/issues/50).
Inherited operation enumeration, effective resolution automation, deployment ownership
and profile-aware coupling acceptance remain open. The real-parser regression suite
compiles isolated fixture libraries with `javac --release 17 -proc:none` and inspects
the resulting JARs; no fixture application or serializer runs. Passing synthetic
regressions does not establish general accuracy.

The integration uses the locked
[JavaParser 3.28.2 JarTypeSolver](https://github.com/javaparser/javaparser/blob/javaparser-parent-3.28.2/javaparser-symbol-solver-core/src/main/java/com/github/javaparser/symbolsolver/resolution/typesolvers/JarTypeSolver.java)
and [strict/partial ancestor API](https://github.com/javaparser/javaparser/blob/javaparser-parent-3.28.2/javaparser-symbol-solver-core/src/main/java/com/github/javaparser/symbolsolver/javassistmodel/JavassistTypeDeclarationAdapter.java).
