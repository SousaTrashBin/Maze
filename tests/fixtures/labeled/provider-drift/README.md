# Provider operation drift regression corpus

Twelve hand-labeled Spring/Quarkus source-fragment cases compare current provider declarations with current documentation. Labels follow literal annotations and manually selected specifications, not analyzer output. Agreement and parameter-name controls accompany undocumented operations, method and prefix mismatches, and constrained route templates.

Only positive supported generated declarations warn. Declared-only operations remain coverage gaps. All cases retain generation limits; zero findings do not establish complete agreement or runtime behavior. These fragments are not representative applications or dynamic ground truth. Target bodies must never execute.

Run the fixed source stack from the repository root:

```bash
uv run --locked --no-sync python -m orchestrator.evaluation \
  --manifest tests/fixtures/labeled/provider-drift/manifest.json \
  --output /tmp/maze-provider-drift.json
```

Coverage gaps keep precision/recall null and can produce exit 1 even when finding
labels match. Analyzer failures are incomplete cases, not clean controls or
missed findings. Inspect counts/reasons. Retained generation.json files preserve
fixture provenance; normal selections come from owned source and resolved
context. Extraction variants/prepared comparisons are retired; their dated
results are not current detector measurements.
