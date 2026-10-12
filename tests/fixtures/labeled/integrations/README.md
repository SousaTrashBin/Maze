# Research integration pilot

Twelve controlled source cases compare native MAZE, Code2DFD preparation,
AutoOAS preparation and both integrations together. Each uses the same selected
deployment context and one labeled detector. No target application is compiled,
started or contacted; the analyzer tooling may compile its own helpers.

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
Native findings can correctly describe the supplied specification while disagreeing
with the source oracle. Those mismatches demonstrate stale-input effects, rather
than necessarily a defect in MAZE's compatibility predicate.

```bash
uv run python -m orchestrator.evaluation \
  --manifest tests/fixtures/labeled/integrations/manifest.json \
  --compare-integrations --output /tmp/maze-integration-comparison.json
```

Use a new output path. The sibling `*-artifacts` directory retains each preparation
and case result. Every variant reports matched/missed labels, extra findings,
unevaluated cases, binding counts, coverage and preparation/detector seconds.
Failures remain incomplete, not misses or clean controls. Source identities stay
fixed across variants; sources, labels and analyzer code must remain unchanged.

The comparison command returns nonzero for finding mismatches or incomplete engine
runs. Coverage alone does not fail this ablation command; aggregate precision and
recall stay null when evidence is partial or coverage differs from labels. The
legacy single-detector evaluator retains its stricter coverage exit behavior.

Timing is a sequential single run with fixed variant order and installed-tool
cache effects. It excludes setup and artifact writing and measures full preparation
plus only the case's detector, not the full logical pipeline. Concurrent workloads
and cache order prevent a reliable speed ranking. Code2DFD receives MAZE's shared
client bindings; agreement on those bindings is not independent accuracy evidence.
