# Report presentation inventory

Verified against the complete registered inventory (eleven core and four optional
supporting checks), existing unit/integration/E2E fixtures, historical Scrimfinder
pillar reports under `reports/`, and fresh real-tool fixture reports. Security and
energy have no implemented analyzers. Legacy protobuf helpers are not an additional
registered compatibility check. Neither green findings nor bounded capabilities
prove complete analysis.

All grouping keys also contain check identity and severity. Each group is a shared investigation subject, not an assertion of one root cause. Overview groups and raw findings have separate
counts. Overview shows every group and disagreement, including INFO, with exact differences, positioned source declarations and compact context. Recognized boilerplate already covered by a specific title is omitted; original messages remain in full views and JSON. Detailed adds every finding's complete details; debug adds original tool messages, check statuses, positioned coverage and capabilities. Overview keeps a short partial-analysis notice when necessary. Coverage explanations, locations and analyzer notes appear in detailed/debug only; those views retain every entry. Analyzer failures remain visible in overview. Skipped-check reasons appear only in detailed/debug; the overview retains the partial-analysis notice.

| Registered check | Overview entities and safe grouping key | Detailed evidence / limits |
| --- | --- | --- |
| gRPC compatibility (Buf) | Specific titles carry known service/RPC identities; overview keeps the diagnostic contract and reference contracts, suppressing repeated role/RPC/direction extras when unambiguous. Multiple compared contracts remain visible. Quoted diagnostic values are emphasized; the standard compatibility-links footer appears in full views. Key includes pair, direction, RPC service, contract inventories and diagnostic contract path | Every field/type/streaming rule and comparison context; original Buf messages in debug. Structured Buf rows do not identify individual RPC operations, so RPC-level rule findings remain singleton groups; no source consumer/server bindings. |
| REST compatibility | Titles identify consumer, producer, HTTP method and route; request/response shape overviews retain the contract path and omit repeated role/direction extras when those facts are unambiguous. Scalar response comparisons show status, media and both declared types. Key includes pair/method/route/category | Every source call/declaration location, missing route/method, query/header, request and response shape disagreement; bounded serialization/media evidence only. Repeated calls to the same operation can share a group; exact call sites remain in details. |
| OpenAPI evolution (oasdiff) | Specific titles carry service and operation; Before/After contract paths replace repeated service/operation/direction extras when unambiguous. Exact generic removal boilerplate is omitted when the title explains it; other differences remain. Key includes service/method/path/direction (one selected contract per service per invocation) | Every original tool finding and comparison entity; rule-specific severity. Does not establish consumer use. In-memory generated contracts have no source path. Baseline paths are not linked to the current revision. |
| API version routing | Service, route list and declaration; **singleton** because facts lack method/column identity | Individual routing-policy warning; custom version strategies are outside bounded coverage. Separate declarations remain separate even on one source line. |
| Dependency cycles | Cyclic service set and representative witness path; key is full SCC service set | Existing deterministic witness finding for every cyclic component; possible dependencies, no runtime deadlock assertion. |
| Message chains | Exact ordered dependency path and configured threshold; key is full ordered path | Every path witness and budget warning; any detector search budget gap remains visible. Paths are not request traces. |
| Hub dependencies | Service, incoming/outgoing peers and degree/threshold; key is service plus degree direction | Individual in/out warnings; incoming and outgoing remain separate; no bottleneck guarantee. |
| Chatty calls | Consumer, destination, known method/path, source call site with column; key includes service pair and exact positioned call/route | Each imperative-loop candidate; iterations, frequency and energy unknown. No grouping merely by file or destination. |
| Shared databases | Normalized credential-free resource identity and service set; key includes resource and full service set | Existing sharing finding; no concurrent-write or corruption claim. JDBC connection and selected SQLite Compose declarations retain real source positions. |
| Shared libraries | Maven artifact and all consumer module roots; key includes group/artifact/full module set | Existing coupling finding; modules may be libraries rather than services. Does not infer API compatibility or consumer bindings. |
| Hardcoded endpoints | Rule/message and exact source location/context; **singleton**, because Semgrep adapter does not retain structured resource identity | Every source finding and rule; no inference of a common endpoint/root cause from source text or a shared file. Literal source evidence and exact source path are attached as presentation entities; service ownership is not retained by this check. A null grouping identity keeps each finding separate. |
| OpenAPI tooling (supporting) | Module artifact and manifest; key includes manifest/group/artifact | Individual missing-tooling declaration; external parents/transitives are not resolved. Does not prove a missing actual API contract. |
| Protobuf declarations (supporting) | Known owner and concrete proto path, missing-declaration categories; key is exact contract path | Every syntax/package/java_package warning; grouping local declarations does not imply cross-service incompatibility. |
| JSON validation (supporting) | Service, parameter/type and declaration; **singleton** because facts lack method/parameter columns | Every missing annotation warning; annotations do not prove constraints or custom validation. Richer method/parameter columns are unavailable. |
| Controller layering (supporting) | Service, controller and declaration; key includes service/file/line/controller | Individual repository-field heuristic; does not prove CRUD-oriented decomposition. |
| Security / energy | NOT_IMPLEMENTED, reason, incomplete coverage and null metrics | No findings, security score or energy estimate are claimed. |

Presentation metadata is attached where structured facts are available. It does
not replace locations, issue strings, rules or tool messages. `Violation` equality
and hashing exclude this metadata, preserving detector identities/deduplication.
Finding JSON adds optional `presentation` (null grouping identity keeps explicit singletons); pillar schema remains 3. Historic schema-1 pillar reports still require regeneration and are rejected by the gate. Declared
OpenAPI path inventory is preserved in preparation schema 16 (regenerate older
artifacts). Prepared paths are relative and checked for containment syntax. Contracts
with no retained source path explicitly say `path unavailable`.

For live reports using existing CLI options, see [feedback commands](feedback-commands.md).

## Reproduce the examples

```bash
make setup
uv run python -m scripts.report_examples --output reports/presentation-examples
```

The nine original examples retain `before.txt` (recorded pre-change overview snapshots). SQLite, topology and the scalar REST response example were added later without historical snapshots. All directories contain `report.txt` (overview), `detailed.txt`, `debug.txt`, `report.json`
and `summary.md`. The gRPC example uses `labeled/grpc-broken` plus a second explicit
Reply field mismatch (`size #2`). REST uses
`labeled/cross-service/quarkus-request-dto-mismatch` unchanged; database uses
`labeled/cross-service/database-shared` unchanged. OpenAPI uses `microservices`
with orders paths removed against `openapi/baseline`. The clean and incomplete examples use `spring-rest-clean` and `rest-unresolved-response` unchanged. The failure example uses explicit synthetic failure/skip diagnostics; security and energy show the existing placeholders. All are synthetic fixtures, not dynamic ground truth. The recorded before snapshots live in [before/](before/) and are copied during regeneration; no legacy renderer is maintained. The partial check inventories illustrate presentation
and are not valid complete pillar inputs to gate policy.

Select a view on either CLI:

```bash
uv run python main.py --target tests/fixtures/microservices --all --view overview
uv run python main.py --target tests/fixtures/microservices --all --view detailed
uv run python main.py --target tests/fixtures/microservices --all --view debug
uv run python -m orchestrator.pipeline run --target tests/fixtures/microservices --output /tmp/maze-overview --view overview
uv run python -m orchestrator.pipeline run --target tests/fixtures/microservices --output /tmp/maze-details --view detailed
uv run python -m orchestrator.pipeline run --target tests/fixtures/microservices --output /tmp/maze-debug --view debug
```

`analyze --target … --prepared … --pillar logical --output …` accepts the same
`--view` options. `--debug` overrides any `--view` choice. Markdown always starts
with overview and includes expandable detailed/debug evidence. Each saved report
view has the same complete JSON and therefore the same policy inputs.

## Review layout and design references

The compact summary reports the existing outcome, distinct group/finding counts and
a short partial-analysis notice when applicable. Full analysis limits appear only in detailed/debug. Severity sections put errors first, followed by warnings and
information. Each issue starts with severity and a specific title, followed by
numbered source declarations when real coordinates are available. Precise disagreements
remain visible; supporting context uses readable labels and concise `Help:` guidance. There are no group IDs,
Evidence/Captured-context headings or consequence/review/uncertainty blocks. Original
observations remain verbatim in the model; presentation never parses them to invent
field identities, source bindings or a root cause. Every investigation group is shown. Overview displays three distinct observations and
two representative source frames (six lines each), with explicit omission counts.
Detailed/debug and JSON retain every finding and location.

Terminal output uses [Rich](https://rich.readthedocs.io/en/stable/console.html), inspired by
[annotate-snippets](https://github.com/rust-lang/annotate-snippets-rs),
[SonarQube rule guidelines](https://docs.sonarsource.com/sonarqube-server/2026.1/extension-guide/adding-coding-rules) and
[Oxlint's default format](https://oxc.rs/docs/guide/usage/linter/output-formats.html).
Colored severity, file/line headers, numbered gutters and syntax highlighting create
a compact compiler-style layout. Source lines are retained during analysis, including
REST declarations and shared database connections. SQLite frames show the selected
Compose environment and mount declarations using YAML parser positions. Flow-style
excerpts exclude unrelated environment values; credential-bearing JDBC URLs are
redacted and marked. Known code diagnostics retain up to two neighboring lines and mark the diagnostic line;
configuration and redacted database excerpts do not expand into unrelated secrets.
No token underlines are inferred.
Prose and paths wrap to the detected terminal width (88 columns when unavailable),
with a 40-column floor and no truncation. Color remains optional and respects
`NO_COLOR`; saved text never contains ANSI. Both CLIs share the renderer.
Markdown uses native headings and lists. Report context, full evidence and debug
messages are expandable; only source snippets and original multiline messages use
code fences. Repository text is escaped so it cannot supply headings or HTML controls.
GitHub source links require a clean tracked checkout, a matching full commit ID and
an identifiable origin. Unknown/untracked paths stay readable. Baseline contracts
remain paths because reports retain a baseline fingerprint, not its source revision.

## Before / after excerpts from the generated fixtures

These excerpts come from the synthetic examples. Before snapshots preserve the old
overview; after reports contain the specific titles, disagreements and source declarations.

| Fixture | Before overview | After overview |
| --- | --- | --- |
| REST | `REST consumer/producer disagreement`; `request shape (1)` | `consumer's request for POST /api/items differs from producer's contract.` Evidence includes producer `name (boolean)` versus consumer `Item.name (java.lang.String)`, both roles, contract and call location. |
| gRPC | `gRPC contract disagreement`; `FIELD_WIRE_JSON_COMPATIBLE_TYPE (2)` | `consumer and producer declare different gRPC schemas for shop.Shop.` Both contract paths and the original count #1 / size #2 type changes are visible. Each replica direction remains separate; client/server bindings stay unresolved. |
| OpenAPI | `OpenAPI evolution disagreement` | `orders's updated API contract removes POST /api/v1/orders.` Baseline/current paths and the exact oasdiff rule remain visible. |
| Database | `Shared database reference` | `consumer and producer reference the same database.` Real connection declarations appear with file/line coordinates; the exact resource and service set remain visible. |
| Incomplete coverage | `UNKNOWN_SCHEMA`; generic limit, exact case in debug | `Unresolved payload, media or routing evidence`, in detailed/debug, with `Client.java:5` and the unknown success-response shape. Overview only indicates partial analysis. Outcome remains PASSED under the existing permissive coverage policy. |
| Analyzer failure | `1 error` although no application findings; `Analysis incomplete` | `Reported outcome: INCOMPLETE`; `0 findings`; explicit analyzer failure; the skipped comparison remains available in detailed/debug. The failure is not presented as an application defect. |
| Clean | `Analysis passed`, repeated zero counters | One group/finding count line, bounded-check notice and `No findings in the analyzed scope. This does not prove application correctness.` |
| Security / energy | `NOT_IMPLEMENTED`; null metrics | `NOT_IMPLEMENTED`; explicit missing analyzer and no score/estimate; null metrics. These statuses are deliberately preserved. |

Generated outputs are local under `reports/presentation-examples/`. The nine original cases retain
`before.txt`; every case has `report.txt`, `detailed.txt`, `debug.txt`, `summary.md`, `report.json`
and `terminal.svg` (a color preview of the same synthetic overview).
The source fixtures and presentation snapshots are portable repository inputs;
generated reports remain ignored.

REST request type disagreements retain typed diagnostic fragments, emphasizing the mismatched field names and both types in terminal and Markdown. The exact DTO field declaration is shown when extraction retained its location. Original observations remain unchanged; missing evidence receives no guessed highlighting or source position.
Buf descriptor comparisons retain compiler-provided source coordinates and capture
exact excerpts, without parsing messages to infer RPC operation identities.
OpenAPI evolution rows retain an operation but no source line; missing source remains explicit.
Existing JSON evidence is preserved; retained source excerpts are additive typed
presentation metadata. Finding severities, grouping identities, fingerprints,
exit codes and gate decisions remain unchanged.

## Compiler-style layout validation

`make check` passed Ruff, mypy, 76 unit tests, 80 real-tool integration tests,
14 CLI E2E tests and actionlint (170 tests). Regression checks cover complete
source wrapping, unchanged policy decisions, retained declarations after file
changes, real SQLite YAML positions and credential redaction. The additional
synthetic SQLite preview is available locally at
`reports/presentation-examples/sqlite/terminal.svg`, with its source declarations
from the synthetic source fixture under `examples/reporting/sqlite/`.

REST scalar response comparisons retain typed status/media and producer/consumer
types. Overview uses a compact comparison such as `HTTP 202 (application/json):
producer declares object; consumer expects java.lang.Integer.` Both types receive
bold red terminal emphasis and bold Markdown emphasis. Full views retain original
messages and role/operation/direction extras; JSON finding messages and policy
remain unchanged. Missing type evidence falls back to the original message.
The synthetic `rest-response` example and existing REST-response feedback command
exercise this case. Twelve example directories are now generated.

gRPC overview highlights quoted diagnostic values (field number/name, message and
types) as display text. It infers no field identities, runtime roles or source
positions from prose. Only Buf’s recognized standard documentation footer and
redundant prefix are omitted in overview; original messages, links and comparison
context remain in detailed/debug and JSON. Titles already contain unambiguous
service/RPC facts, so those extras are omitted. The primary contract location and
reference contracts remain visible; additional compared contracts remain visible
when the primary location cannot represent the whole inventory.

Finding IDs follow `maze:<descriptive-kebab-case-key>`, independently of gate check IDs.
Pillar report schema 4 deliberately rejects legacy artifacts and rule-specific labels;
regenerate reports and update labels. Severity sorts first, then catalog review priority.
Both CLIs support `--no-color`; ordinary fonts suffice and dumb terminals use ASCII
ornaments. Source snapshots survive later checkout edits; missing evidence is explicit.

REST route/method mismatch excerpts use the AST-owned HTTP and path annotation spans,
including multiline annotations, rather than neighboring declarations or unrelated
resilience annotations. Other findings keep their bounded context. Routing excerpts
survive preparation round trips and are rendered from retained evidence; no source
positions are inferred from diagnostic prose. Rerun preparation for older analyzer
fingerprints and run `make setup` after updating the Java helper.
