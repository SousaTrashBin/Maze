# Static topology recovery cases

Twenty-eight Spring/Quarkus source-fragment cases cover acyclic/cyclic declarations, parallel evidence, helper/programmatic clients, reviewed external destinations, selected profiles, supplied/absent/omitted variables, ambiguous aliases, deployment/database non-call relationships, and annotation/receiver lookalikes. Labels are defined from source/configuration before analysis. Annotated clients need not execute to count as declared dependencies. Literal programmatic construction and calls establish possible dependencies, not reachability.

Expected edges are unique source/destination pairs; unresolved labels identify owned declaration locations. Unsupported programmatic recovery is deliberately measured as a miss. Custom annotations/receivers must not produce framework dependencies; extras are defects to record rather than labels to rewrite. All cases are source fragments, not runnable benchmark applications or dynamic ground truth.

Selected-context cases permit shared Code2DFD bindings. Helper, lookalike and non-call controls intentionally omit deployment context so the engine's own extraction is observable. Context manifest files are retained but only selected where the manifest names them. Engine failures remain separate from edge and finding misses.

```bash
uv run --locked --no-sync python -m orchestrator.evaluation --manifest tests/fixtures/labeled/topology/manifest.json --output /tmp/maze-topology-evaluation.json
```

Use a fresh output path. Nonzero exit may identify genuine label disagreements; partial coverage is not evidence of complete recovery. No target is started or contacted.

The fixed stack retains known helper-edge/cycle misses in `spring-helper` and
`quarkus-helper`; keep labels and report the misses rather than weakening the
oracle. Recovery counts and coverage limits are separate from runtime truth.
