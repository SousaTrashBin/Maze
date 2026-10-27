# Controlled REST runtime pilot

These are runnable evaluation fixtures, independent of the original benchmark
snapshots. Spring Boot 3.0.5 and Quarkus 3.7.1 each have a provider and a typed
framework client. Maven compiles Java 17 bytecode; run with JDK 21 in CI.

`manifest.json` freezes eight cases and their independently specified outcomes.
Materialize a case by copying its `source` directory into an empty temporary
directory, then copying its optional `overlay` directory over that copy. Preserve
all relative paths. Never build in this fixture directory: build artifacts would
change static source identity. Each overlay changes exactly one Java source file.

The compatible provider accepts `{"value":"not-a-number"}` on POST `/api/items`
and responds `{"value":"provider-ok"}`. `oracle.json` specifies this protocol
independently of generated OpenAPI. The route control omits `/api`; the request
control changes the provider field to `Integer`; the response control changes the
consumer field to `Integer`. The actual pinned frameworks reject the invalid
request scalar differently: Spring returns HTTP 400; Quarkus RESTEasy classic
returns HTTP 500 with a deserialization-error body. The initial Quarkus 400
expectation was corrected after three matching observations; the independent
compatibility label remains a request-contract mismatch. Nonnumeric payloads prevent permissive numeric
coercion from hiding these mismatches.

In a materialized Spring case:

```sh
mvn --batch-mode --no-transfer-progress package -DskipTests
java -jar provider/target/spring-provider-1.0.jar
# In another process in the same directory, once port 18081 is ready:
java -cp 'consumer/target/classes:consumer/target/dependency/*' pilot.Consumer
```

In a materialized Quarkus case:

```sh
mvn --batch-mode --no-transfer-progress package -DskipTests
java -jar provider/target/quarkus-app/quarkus-run.jar
# In another process in the same directory, once port 18082 is ready:
java -cp 'consumer/target/classes:consumer/target/dependency/*' pilot.Consumer
```

Both providers bind to loopback. Ports are fixed so source URLs remain visible to
static extraction; serialize cases and reject an occupied port before startup.
The deployment manifest explicitly binds that loopback authority to the provider;
this supplies reviewed destination evidence for static analysis without guessing
that every localhost endpoint is an application dependency.
Terminate the provider and discard the materialized directory after every case.
The consumer emits a JSON observation with HTTP `status`, typed `decoded` outcome,
`value` and exception class `failure`; exit 0 means typed decoding succeeded.
A transport failure leaves `status` null and is incomplete evidence, never a
confirmed contract mismatch.

Run three isolated repetitions with seeds 42, 43 and 44. These exact probes are
deterministic; the seeds distinguish the surrounding generated experiments, not
new input coverage in the typed consumer. Bound startup to 120 seconds and an
experiment to 600 seconds. Keep process/startup records, source and built-artifact
hashes, probe output and request/response witnesses outside the source tree.

Run the complete pilot with the existing optional evaluation dependencies:

```sh
uv sync --locked --extra evaluation
uv run --locked --no-sync python -m orchestrator.evaluation.runtime.pilot --output /tmp/maze-pilot --execute
```

Omit `--execute` to print the plan without building, writing results or contacting
services. The runner keeps static preparation, source snapshots, build hashes,
process lifecycle, independent HTTP witnesses, typed client outcomes and seeded
Schemathesis/JUnit evidence separate. Fixed-probe matches do not mean the generated
experiments passed: negative/fuzz cases may expose additional 415/500 responses.
Static metrics retain unsupported coverage and missed findings rather than treating
those cases as proven clean. The GitHub evaluation workflow uses the selected WSL
runner and JDK 21; quality and static benchmark jobs never start these fixtures.

Runtime experiment evidence now uses schema **2**. Regenerate older runtime
experiments before importing them into the pilot; schema-1 records lack the required
admissibility evidence. This does not change preparation or pillar schemas.
The standalone runner records the selected checkout's actual revision, source-local
dirty state and verification reason. A mismatched revision claim makes observations
incomplete; materialized non-Git snapshots retain unavailable checkout verification.
An already-running deployment remains explicitly unverified by that runner, even
when its generated tests pass. Source changes, runner startup failures and missing
or malformed trace input retain incomplete records and the original test outcome.

The pilot additionally binds the original fixture, optional overlay, materialized
source and original build inputs by content. It rechecks their checkout identities
and permits new build files only beneath Maven `target` directories. Built artifacts
are checked around trials and on failure; changes invalidate earlier saved witnesses
while preserving their originally observed outcomes. Keep the fixture checkout at
the recorded revision throughout a pilot run.

Before and after generated experiments, the pilot independently checks that the
loopback listener belongs to the launched provider's process group: Linux uses
`/proc` socket/process observations, and macOS uses `lsof`. An unrelated listener or
unavailable ownership observation makes the case incomplete. This establishes local
process ownership, not remote deployment authenticity or complete runtime behavior.

The Spring pair uses `postForObject` to exercise the implemented request/response
subset; `exchange` destination recovery has its own labeled static control and
its payload semantics remain unsupported. Probe JSON output does not create or
configure an application ObjectMapper, so measurement instrumentation does not
change the modeled wire serializer selection. Earlier feasibility snapshots used
`exchange` and remain historical observations with their original source hashes.
