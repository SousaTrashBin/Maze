# Research integrations and evaluation

`make setup` installs checksum-pinned forks and isolated analyzer environments.
The [toolchain lock](../../toolchain.lock.json) records revisions and checksums;
[Java helper maintenance](../../tools/java/README.md) covers native tooling.
These analyzers inspect source or supplied artifacts without starting targets.

Both CLIs default to `--extraction-mode research` and `--contract-source auto`.
Code2DFD supplies qualified topology; AutoOAS owns covered provider inventories
and schemas. Native parsing supplies consumer contracts, serializer direction,
response/routing witnesses, loop locations and specifically uncovered dependencies.
Use `--extraction-mode native` for an explicit comparison. Engine failures remain
incomplete; no successful native substitution hides a failed engine.

## Code2DFD

```bash
uv run --locked --no-sync python -m orchestrator.pipeline prepare \
  --target /path/to/services --output /tmp/maze-prepared --code2dfd
uv run --locked --no-sync python main.py \
  --target /path/to/services --graph --code2dfd
```

The [Code2DFD fork](https://github.com/SousaTrashBin/code2DFD/tree/c47edc5a1bd46a9cfc39ce750a0984d130fc78de)
extracts architecture from an isolated source snapshot. Its Quarkus extension
recognizes bounded MicroProfile REST-client declarations and literal configuration.
Use a [deployment context](../deployment/README.md) to select profiles, environment
aliases and gateway routing; omitted overrides remain unknown.

Preparation retains engine identity, source ownership, relationship kinds and
locations in `architecture.json`, excluding raw configuration and credentials.
Application-call edges require a matching MAZE-owned HTTP site and destination.
Bounded RestTemplate `getForObject`/`exchange` sites also qualify without a complete
native REST operation: one supported receiver site per source line, an unescaped
literal URL or literal concatenation, and a destination matching MAZE's resolver.
Selected bindings replace annotated-client witnesses only. Other independently
recovered HTTP witnesses survive selection. Overlapping calls prefer engine
provenance, and supplied bindings remain distinguishable from independent recovery.
Destination witnesses persist hashes rather than raw URL expressions and are
rechecked against source, receiver facts and configuration on reload.
Reload statically reparses witness-owning services with their complete retained
source/dependency inputs; it does not rerun Code2DFD or AutoOAS. Pillar checks reuse
the verified facts. This rejects forged supported-receiver flags in saved bundles.
Uncorroborated relationships remain research evidence with coverage reasons;
deployment, broker and database relationships are separate from HTTP calls.
Supplied MAZE destination bindings are corroboration, not independent recovery.
Headless protocol 2 preserves all distinct parallel source witnesses with checked
relationship/evidence IDs, origin and metadata scope. Merged upstream labels remain
relationship-level evidence; neither declarations nor IDs prove invocation.
Preparation schema 25 rejects older bundles; regenerate them with `prepare`.
Unsupported metadata fails explicitly, and unresolved Feign candidates retain
coverage without a guessed destination.

## Provider generation

[AutoOAS](https://github.com/SousaTrashBin/AutoOAS/tree/34ad9f97aa2ca95531efcaf237bcceb5ae18d4e1)
reuses Spoon and upstream endpoint/schema transformers for supported Spring MVC
and Quarkus Jakarta JAX-RS source. SmallRye uses explicitly supplied compiled
inputs. See the [generation manifest, selection and limits](../openapi/README.md).
MAZE preserves generated and declared evidence separately. Neither generator
establishes full implementation, serializer or runtime registration behavior.
AutoOAS protocol 2 retains qualified operation source locations and method
identities. Missing reviewed inputs produce explicit coverage rather than guessed
framework, profile or deployment prefix.

## microFreshener pilot

```bash
uv run --locked --no-sync python -m orchestrator.pipeline prepare \
  --target /path/to/services --output /tmp/maze-prepared
uv run --locked --no-sync python -m orchestrator.pipeline pilot-microfreshener \
  --target /path/to/services --prepared /tmp/maze-prepared \
  --output /tmp/maze-microfreshener-pilot
```

The [microFreshener fork](https://github.com/SousaTrashBin/microFreshener-core/tree/feat/maze-headless-evidence)
uses MAZE's shared database and direct-client resilience facts. Defaults are shared
persistence and wobbly interactions; repeat `--detector shared-persistency` or
`--detector wobbly` to select them. Other catalog entries explicitly skip.
Suggestions are retained as options and do not change target source.

Wobbly evidence covers declared Quarkus 3.32.2 and OpenFeign 4.3.0 / Feign 13.6
models. A warning requires known absence of both response-wait protection and
modeled fault tolerance. Missing annotations, unsupported versions, custom clients
and uncertain configuration remain unknown. Connect/retry/fallback/health settings
do not prove response-wait protection; caller wrappers and execution paths are
outside this model. See [resilience fixtures](../../tests/fixtures/labeled/resilience/README.md).

Use a new output directory and repeat `--baseline` if it was prepared. Schema-2
`microfreshener.json`, text and Markdown reports retain findings, coverage and
source/preparation/context/engine identities. Only shared persistence has a native
comparator, using shared facts. Completed partial analysis can exit 0; failure or
disagreement exits 1. Pilot artifacts cannot replace pillar reports or required
logical checks. Upstream historical team/refiner tests have known failures outside
the selected detectors; security and energy remain unimplemented.

## Labeled static evaluation

```bash
uv run --locked --no-sync python -m orchestrator.evaluation \
  --manifest tests/fixtures/labeled/cross-service/manifest.json \
  --output /tmp/maze-cross-service.json
uv run --locked --no-sync python -m orchestrator.evaluation \
  --manifest tests/fixtures/labeled/integrations/manifest.json \
  --compare-integrations --output /tmp/maze-integrations.json
uv run --locked --no-sync python -m orchestrator.evaluation \
  --manifest tests/fixtures/labeled/topology/manifest.json \
  --compare-integrations --variant native --variant code2dfd \
  --output /tmp/maze-topology.json
```

Select a new output outside the dataset. Manifest 3 labels detector findings and
coverage; manifest 4 additionally requires owned topology/unresolved-location
labels and comparison mode. For one topology run select `--variant native`.
Without variant selection, comparison runs native, Code2DFD, AutoOAS and combined;
generation inputs are required only for selected generation variants.

Comparison schema 4 retains per-case bundles, timing, recovery evidence and changes
from native. Single-detector reports use schema 2. Fingerprints freeze sources,
labels and analyzer identity. Engine failures remain incomplete, separate from
missed findings; partial coverage keeps finding precision/recall null. The
single-detector command exits nonzero for coverage gaps/mismatches, while comparison
exits nonzero for finding/topology mismatches or engine failures.

These hand-authored source fragments are regression evidence, not representative
applications or dynamic ground truth. One sequential timing run includes cache
and ordering effects and cannot establish a performance ranking. Corpus READMEs
record labels and limits. No integration implements the security or energy pillars.
