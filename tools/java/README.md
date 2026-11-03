# MAZE Java source helper

`MazeJavaFacts` runs the JavaParser extractor as an isolated analyzer process.
Setup compiles this helper with `--release 17`; it runs on JDK 21+ and parses
stable Java 21 source. Setup also builds the pinned AutoOAS analyzer. Neither step
builds, initializes, or executes target application classes.

The `maze.facts` package separates source input validation, parser construction,
HTTP declarations/calls, messaging, DTO properties/policy, and typed output.
The parser resolves only JDK types and owned/project-local library source. Target
JARs and class files are never solver inputs. A library's source may aid resolution
without being emitted as another service's declarations or call sites.

Keep unknown types, media, serialization, registration, and body presence explicit.
Parse errors and malformed analyzer output cannot become successful analysis.
The helper does not infer arbitrary dataflow, inherited DTO wire layouts, custom
serializers, or runtime converter behavior.

`orchestrator/core/tooling/java_helpers.py` owns the helper's source inventory and
compiled identity. Tool installation verifies source, helper classes, and analyzer
JAR checksums. Rebuild after changing Java source:

```bash
make setup-tools
make check
```

Real analyzer regressions cover extraction and helper installation integrity.
Prepared model serialization/replay and compiled-target OpenAPI helpers have been
removed; callers consume captured application models.
