# Directional wire regressions

Ten independently labeled Spring/Quarkus source-fragment cases test nested List DTOs,
Jackson names, asymmetric numeric shapes, missing serializer evidence and wildcard
abstention. Provider classes are unannotated containers with a renamed numeric leaf.
Generation reuses the installed source-only AutoOAS engine. These are static labels,
not representative accuracy evidence or executable service ground truth.

Coverage is a multiset: the labels retain separate request/response runtime limits,
leaf value constraints, response primitive-presence uncertainty and unsupported
generation. Finding labels were fixed before execution; coverage multiplicities
were corrected after reviewing those obligations.

`manifest.json` preserves that original structural population and its uncertainty
obligations. `manifest-presence.json` adds the bounded presence-policy extension on
the same unchanged sources, preserving the four original structural errors and
all compatible controls. Bounded AutoOAS generation does not establish presence
or nullability policy, so missing nullable annotations cannot produce policy
warnings. Declared-contract policy risks are tested separately in the real-parser
presence suite. Missing serializer selection still abstains.
Default Jackson primitive input absence is now modeled as tolerated, replacing
that previous coverage obligation. The integration gate checks errors and the
absence of unsupported policy warnings; representative precision/recall remain null.

Run either retained label population through the same fixed stack:

```bash
uv run --locked --no-sync python -m orchestrator.evaluation \
  --manifest tests/fixtures/labeled/wire-contracts/manifest.json \
  --output /tmp/maze-wire-structural.json
uv run --locked --no-sync python -m orchestrator.evaluation \
  --manifest tests/fixtures/labeled/wire-contracts/manifest-presence.json \
  --output /tmp/maze-wire-presence.json
```

Outputs must be outside the dataset. Nonzero exits include partial/unmatched
coverage; check counts/engine failures separately. The two manifests preserve
different coverage obligations over overlapping sources; do not combine them as
independent applications or relabel them to force a pass. Retained generation.json
and generation_manifest fields are historical provenance, not normal product
selection inputs.
