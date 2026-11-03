# OpenAPI evidence

MAZE reads declared OpenAPI documents and derives bounded provider contracts from
owned Java source through AutoOAS during ingestion. It never compiles application
classes, loads target JARs, runs application generators, or invokes API endpoints.

Declared documentation and source-derived provider evidence remain separate.
Logical checks prefer covered source-derived provider operations for compatibility
and compare them with independent documentation for drift. Unresolved frameworks,
profiles, prefixes, source types, registration, or serializer behavior retain
coverage limits; no missing fact becomes a successful compatibility claim.

Use the ordinary scan command, optionally selecting a local deployment context:

```bash
uv run --locked --no-sync python -m orchestrator.pipeline run \
  --target /path/to/services --output /tmp/maze-report
```

`--baseline PATH` compares independently captured baseline contracts. Baseline
absence is reported explicitly. A single `--deployment-context PATH` supplies
reviewed local configuration/deployment selections when automatic selection is
ambiguous. No separate provider-generation manifest or prepared bundle is needed.

See [source integrations and evaluation](../integrations/README.md) for analyzer
ownership and evidence limits.
