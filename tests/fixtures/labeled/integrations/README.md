# Fixed-stack integration regression cases

Twelve controlled source cases exercise REST/topology findings through the same
Semgrep/JavaParser/Code2DFD/AutoOAS ingestion and application model as normal
analysis. Each uses one labeled detector and, where declared, one selected
deployment context. No target is built, started or contacted.

For each of Spring and Quarkus, the cases are:

| Case | Source declaration oracle | Declared contract input |
| --- | --- | --- |
| aligned-clean | Consumer requests the provider's `/api/items` | Agrees |
| aligned-broken | Consumer requests undeclared `/api/removed` | Agrees with provider |
| stale-clean | Consumer requests the provider's `/api/items` | Incorrectly declares only `/api/legacy` |
| stale-broken | Consumer requests undeclared `/api/removed` | Incorrectly declares that route |
| acyclic | Consumer client targets producer | Agrees with provider |
| cycle | Consumer and producer client declarations form a directed cycle | Agrees with provider |

The manifest labels were specified from these source mutations, independently of
analyzer output. Cycle labels describe declared dependencies, not proven executed
calls or deadlocks. REST labels concern routes, not deployed response behavior.
Provider bodies deliberately throw rather than execute application work. Generated
success-response coverage can therefore be missing even when routes agree.
These are source fragments, not runnable framework applications, dynamic ground
truth or an expert-reviewed representative corpus. Deliberately stale inputs favor
source-derived contracts; include aligned controls and retain this selection bias
when interpreting results.
Declared documentation and source-derived provider contracts retain separate
origins; documentation alone is not independent provider evidence.

```bash
uv run --locked --no-sync python -m orchestrator.evaluation \
  --manifest tests/fixtures/labeled/integrations/manifest.json \
  --output /tmp/maze-integration-evaluation.json
```

Use output outside the dataset. Reports retain case findings, coverage,
source/tool identities and elapsed time. Misses, extra findings, incomplete or
unevaluated cases, and unmatched coverage produce a nonzero exit. Partial
precision/recall remain null; inspect counts and failure reasons separately.

## Historical research context

These sources were originally authored for a native/Code2DFD/AutoOAS ablation.
That comparison runner and its prepared artifacts are retired. Retained
generation.json files are frozen source-selection/provenance evidence; normal
ingestion derives selections from owned source and resolved context. Current
evaluation has one fixed stack and does not reproduce variants or establish
their performance ranking. Dated results remain historical observations; shared
Code2DFD client bindings are not independent ground truth.
