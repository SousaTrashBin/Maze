# Reports and pipeline jobs

The registry contains **12 core checks and four optional supporting checks**.
Security and energy remain `NOT_IMPLEMENTED`, with null metrics.

## Views and evidence

| View | Content |
| --- | --- |
| Overview | Every investigation group, compact disagreements/source frames, analyzer failures and a short partial-analysis notice |
| Detailed | All findings, source evidence, skip reasons and coverage explanations |
| Debug | Detailed evidence plus check statuses, capabilities, notes and original tool messages |

Both CLIs use `--view overview|detailed|debug`. JSON retains all evidence regardless
of the view. Terminal output respects `--no-color` and `NO_COLOR`; incompatible
terminals use ASCII ornaments. Markdown uses native headings/lists and expandable
full evidence. Verified clean checkout identities enable GitHub source links;
unknown paths and baselines remain readable without guessed links.

Grouping always includes check identity and severity. It describes a shared
investigation subject, not an established root cause. Overview limits each group
to three observations, two source frames and six lines per frame, with explicit
omission counts. Detailed/debug retain every finding and location.

| Check | Grouping/evidence boundary |
| --- | --- |
| REST compatibility | Service pair, method, route and category; call/contract/field evidence and directional wire paths |
| Provider operation drift | Owned generated/declared operation; positive supported source evidence only |
| Buf gRPC compatibility | Contract pair, direction and structured RPC/schema evidence; missing operation identities stay singleton findings |
| OpenAPI evolution | Service, operation and before/after contracts; baseline paths are not linked to the current checkout |
| API versioning | Declaration singleton; missing method/column identity is not guessed |
| Cycles / chains / hubs | Full cyclic service set / ordered path / service and degree direction; possible dependencies only |
| Loop HTTP calls | Positioned call identity, service pair and known route; no inferred call frequency |
| Shared databases / libraries | Credential-free resource or artifact identity and full participating service set |
| Hardcoded endpoints | Positioned singleton; no inferred common endpoint identity |
| Supporting checks | Tooling/declaration/controller identities; JSON validation remains singleton where parameter columns are missing |

Presentation metadata does not change finding equality, severity, policy or raw
messages. Canonical `maze:<rule-key>` finding IDs are distinct from validator
`check_id`s. Pillar schema is **4**; preparation schema is **29**. Incompatible or
stale preparations/reports must be regenerated. Source excerpts are retained
snapshots, including verified AST-owned HTTP/path spans for routing disagreements;
renderers do not reread changed files or infer positions from prose.

Schema 27 retains explicit consumer response-media selections. Regenerate older
preparations after rebuilding helpers with `make setup-tools`; pillar schema 4 is
unchanged. Synchronous four-argument `RestTemplate.exchange` calls with a qualified
literal `HttpMethod` and response `Class` now participate in REST compatibility.
Literal local `HttpEntity`/`HttpHeaders` setup supplies body and Content-Type/Accept
evidence. Conditional setup, escaping or aliased headers, unknown methods,
unsupported overloads and wildcard media retain coverage gaps. Bare request bodies
retain unknown default media; converter selection is not inferred from a starter
dependency alone. Static checks do not construct target objects or invoke clients.

## Reproduce the examples

```bash
make setup
uv run --locked --no-sync python -m scripts.report_examples --output reports/presentation-examples
```

Twelve synthetic examples cover REST request/response disagreements, gRPC, OpenAPI
evolution, JDBC/SQLite, topology, clean/partial/failed analysis, and placeholders.
Each directory contains `report.txt`, `detailed.txt`, `debug.txt`, `report.json`,
`summary.md` and `terminal.svg`. Nine also retain recorded `before.txt` snapshots;
their old wording/options are historical, not current instructions. Partial
inventories illustrate presentation and are not complete gate inputs.

See [feedback commands](feedback-commands.md) for individual live reports.
Source fragments and presentation examples do not establish runtime correctness,
representative accuracy, security or energy efficiency.

## Separate pipeline jobs

For the single-step consumer integration, see the [GitHub Action guide](github-action.md).
The CLI remains usable outside GitHub. Both `run` and `gate` accept
`--require-complete-coverage`.

Use immutable candidate/baseline checkouts and the same analysis settings in every
job. Store artifacts outside both source trees.

```bash
uv run --locked --no-sync python -m orchestrator.pipeline prepare \
  --target /path/to/services --output /tmp/maze-prepared \
  --sample application --revision COMMIT_SHA
uv run --locked --no-sync python -m orchestrator.pipeline analyze \
  --target /path/to/services --prepared /tmp/maze-prepared \
  --pillar logical --output /tmp/maze-reports/logical
# Repeat analyze with --pillar security and --pillar energy and separate outputs.
printf '{"application":"COMMIT_SHA"}\n' > /tmp/maze-expected.json
uv run --locked --no-sync python -m orchestrator.pipeline gate \
  --input /tmp/maze-reports --expected /tmp/maze-expected.json \
  --output /tmp/maze-decision
```

If prepared with a baseline, supply that baseline again to `analyze`. Repeat custom
`--chain-length`, `--hub-degree` and `--include-supporting-checks` in analysis and
gating. `run` coordinates all stages and passes its intended settings automatically.
Use `gate --require-complete-coverage` to reject skips and gaps. `--jobs` supplies
CI job statuses so setup/transfer failures also block acceptance.

The gate verifies expected samples/revisions, preparation/settings identities,
required check inventory and finding/status/count consistency. Missing, duplicate,
malformed or incomplete reports fail closed. Default policy requires logical;
requiring security/energy fails until real analyzers replace their placeholders.
These checks establish consistency, not report authenticity.
