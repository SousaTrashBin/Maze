# MAZE Java helpers

These helpers compile with `--release 17` and run on the selected JDK 21+ as isolated
analyzer processes. The native extractor parses stable Java 21 source using the same
grammar and symbol resolver for direct parsing and service-owned source resolution.
It retains bounded extraction semantics; preview syntax is unsupported. The OpenAPI
helper indexes supplied bytecode without loading target application classes. Dependency
versions and checksums remain in the repository's `toolchain.lock.json`;
`make setup-tools` compiles both helpers with annotation processing disabled.
No Maven or Gradle project is needed to build the helpers.

`MazeJavaFacts` and `MazeOpenApi` remain the process entry points. Their arguments,
JSON keys, array ordering, explicit nulls and failure behavior form the Python
adapter protocol. JSON object member order is not part of that protocol.

| Package/module | Responsibility |
| --- | --- |
| `maze.facts.JavaSourceInputs` | Read service-owned source/dependency inputs or discover source-only inputs |
| `maze.facts.JavaParserFactory` | Construct JDK, owned-source and ordered JAR type solvers |
| `maze.facts.JavaFactsAnalyzer` | Parse files, check duplicate source classes and coordinate extraction |
| `maze.facts.FactDocument.SourceMethod` | Source-owned declaring type, method name/arity and nullable erased signature for engine witness verification |
| `maze.facts.FactDocument` | Typed JSON records, observation kinds and receiver states |
| `maze.facts.AstValues`, `RouteAnnotations` | Bounded AST values and routing/media annotations |
| `maze.facts.HttpDeclarationExtractor` | Controllers, routes, clients, declared responses and source coverage |
| `maze.facts.ProviderResponseFacts` | Qualified method identity and bounded scalar/JSON provider declarations |
| `maze.facts.HttpCallExtractor`, `HttpReceiverResolver` | Loop calls, HTTP calls and receiver provenance |
| `maze.facts.RequestExtractor` | Request-body and validation facts |
| `maze.facts.MessagingExtractor` | Messaging bindings and explicit unsupported patterns |
| `maze.facts.DtoExtractor` | Public DTO/record wire fields, concrete element types and unsupported-shape limits |
| `maze.openapi.OpenApiInputs` | Framework selection and ordered application/dependency inputs |
| `maze.openapi.ClassIndexer` | Directory/JAR indexing, duplicate detection and application ownership |
| `maze.openapi.OpenApiGenerator` | Tooling-only SmallRye scanner configuration and JSON output |

Implementation classes are package-private; only the analyzer facades are public.
Immutable rule sets, media mappings and defaults live beside their owning logic.
Nullable fields retain unknown information; never replace unknown types, media or
body presence with guessed successful facts. Parse failures remain explicit facts,
and invalid/ambiguous dependency or compiled inputs terminate the helper.

`orchestrator/core/tooling/java_helpers.py` defines each helper's source inventory and isolated
compiled output under `.tools/classes/<tool>/`. Installation checks hash all source
modules and all compiled files, including nested classes, with portable relative
paths. Setup clears each helper's compiled directory before rebuilding. Preparation
and evaluation fingerprints include the complete Java source inventory. Changes
require rebuilding helpers and regenerating prepared artifacts.

For maintenance:

1. Change the responsible extractor and keep the adapter protocol stable.
2. Run `make setup-tools`. Unchecked/deprecated Java API warnings fail compilation.
3. Run the relevant real-tool integration tests, then `make check`.

Use explicit imports and Google Java Format style for Java sources. Existing
integration fixtures exercise the actual pinned analyzers; integrity regressions
also reject changed, missing or additional helper modules and compiled classes.

DTO wire facts include qualified Jackson property names, ignore/access direction,
recursive concrete object/array/List/Set types and explicit unknown elements.
Beans, inheritance, maps and arbitrary generic DTOs retain limits. Python binds
those facts to service-owned serializer dependency/customization evidence; the
Java helper does not establish runtime converter selection. Preparation schema 25
also requires explicit nullable provider method, response-type and media fields;
native and portable decoders reject missing/malformed fields and older bundles.
Method identity is independent of scalar eligibility. Scalar comparison requires
one method-specific source witness, default Jackson context, explicit JSON and a
generated 200 schema agreeing with the source declaration. Wrappers, status/media
uncertainty and serializer customization abstain; these are documentation warnings,
not runtime response guarantees.

AutoOAS protocol-2 operation witnesses are checked against source method identities.
The `SourceMethod.line` field locates the declaration's first annotation when
present. The pinned AutoOAS entry point uses the same location convention; its
operation witness must match the exact file, line and method identity even when
annotations and declarations span multiple lines.
On preparation import, MAZE reparses witness-owning services with the complete retained
source/dependency solver inputs to verify qualified methods and supported HTTP
receivers; pillar analysis reuses those verified facts. This is static analyzer
execution, with no target class initialization or application build. Unresolved
parameter types retain null signatures, and cannot establish an exact type match.
