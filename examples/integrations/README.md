# Source analyzers and static evaluation

MAZE uses one fixed source-analysis stack. Semgrep supplies bounded source matches,
JavaParser supplies Java declarations and call/type evidence, Code2DFD supplies
qualified architecture evidence, and AutoOAS supplies source-derived provider
contracts. oasdiff and Buf compare captured contract documents/descriptors.
All source extraction happens during ingestion; logical checks reuse the resulting
application model. Target builds, code generation, bytecode, and endpoint calls
are not inputs to this flow.

Install MAZE's locked analyzer tooling with `make setup`. Setup compiles MAZE's
Java helper and AutoOAS itself; it never compiles a target application.
Analyzer versions/checksums live in `toolchain.lock.json`. Missing tools, malformed
output, timeouts, and cancellation remain failures or explicit incomplete evidence.
Security and energy remain unimplemented with null metrics.

Run independently labeled static fragments through the same model pipeline:

```bash
uv run --locked --no-sync python -m orchestrator.evaluation \
  --manifest tests/fixtures/labeled/cross-service/manifest.json \
  --output /tmp/maze-cross-service.json
uv run --locked --no-sync python -m orchestrator.evaluation \
  --manifest tests/fixtures/labeled/topology/manifest.json \
  --output /tmp/maze-topology.json
```

Outputs must be outside the dataset. Manifest 3 records expected findings and
coverage; manifest 4 adds owned dependency and unresolved-location labels.
Evaluation report schema 3 retains per-case findings, coverage, timing, source and
analyzer identities, and topology recovery counts where labeled. Analyzer failures
are incomplete cases rather than false negatives. Partial coverage suppresses
aggregate precision/recall. Finding, coverage, or topology mismatches produce a
nonzero command result.

These hand-authored fragments are regression evidence. They do not establish
representative accuracy, runtime correctness, energy estimates, or a performance
ranking. Dynamic ground-truth collection is maintained outside this repository.

Version-bounded direct resilience extraction feeds the model-only core check.
Both timeout and circuit breaker must be proven absent for a warning; unknown
versions, configuration, annotations and transports retain coverage. The repository list and OTel collector under
[examples/evaluation](../evaluation/) are retained provenance outside normal
scanning; MAZE does not fetch those repositories or start trace collection.
