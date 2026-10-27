# Directional serializer witnesses

`expected.json` declares inputs and expected results independently of MAZE output.
`SerializerWitness.java` executes only these owned fixture beans with a plain
ObjectMapper. It belongs to dynamic evaluation, never static extraction. There are
no service startup, endpoint calls or framework mapper customization in this subset.

Use the Jackson annotations/core/databind artifacts selected by the existing runtime
fixtures: Spring Boot 3.0.5 manages 2.14.2; Quarkus BOM 3.7.1 manages 2.16.1.
Compile into an empty temporary directory and run once per artifact set with the
matrix's absolute path as the sole argument. Keep the source, matrix, dependency
checksums, exact commands, versions and output outside the fixture tree. No Maven
cache or runtime-fixture dependencies are required by the ordinary quality suite.

The matrix covers private fields/accessors, inferred private mutators, asymmetric
names/types, renaming, aliases, read/write-only/ignored properties, overloaded
setters, absent versus null, null-rejecting setters, required record creators,
ordinary bean required annotations, null inclusion and accepted/rejected unknown extras. These default
ObjectMapper observations do not establish Spring/Quarkus configured mapper policy.
Custom policies and unsupported conflicts must remain unknown in static analysis.

The 2026-10-26 evaluation retained 26 matching cases for each pinned version. The
first run's 25-case expectations and observations remain separate: both versions
rejected empty write-only/ignored beans during serialization and selected a String
setter over an Integer overload. The reviewed matrix records those diagnosed
corrections and adds an independently declared Integer/Boolean ambiguity control.
Records require a present creator property when `required=true`, while explicit
null remains accepted; the same annotation on an ordinary bean does not reject an
absent field. `Nulls.FAIL` rejects explicit null but accepts absence. Default
primitive null becomes zero, while absence preserves the initialized value.

The default feature basis is documented by the Jackson project in
[Mapper features](https://github.com/FasterXML/jackson-databind/wiki/Mapper-Features).
In particular, default `INFER_PROPERTY_MUTATORS` means a visible getter can make a
private backing field writable; getter-only must not be assumed read-only.
