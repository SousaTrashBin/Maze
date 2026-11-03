# Historical logical-validation publication (2026-10-27)

This is archived publication evidence, not current operating instructions or a
claim about today's interfaces/test counts. Runtime pilots and prepared-bundle
schemas below are retired. Use the current [run/setup guide](../../README.md)
and [source evaluation guide](../integrations/README.md).

Reviewed 2026-10-27. This publication combines the verified benchmark/cache
foundations with the completed bounded logical-validation increments. Pending
local performance changes are excluded.

## Local validation

- 461 tests passed with zero skips: 219 unit, 214 integration, 28 E2E.
- Ruff checks/formatting, mypy and actionlint passed.
- The exact final analysis sources and tool pins match the previously verified
  logical-feature tree; the prerequisite adds reviewed CI/install-cache behavior.
- Unit tests ran through the repository Makefile. Integration/E2E cases were
  discovered unchanged and scheduled in isolated module workers by a temporary
  local unittest harness. That harness is not shipped. Serial reproduction uses:

```bash
make setup
make check
```

No new remote test run is required for this publication. Commit-scoped CI skip
markers preserve the normal workflow configuration for subsequent changes.

## Implemented behavior and evidence

- Owned JSX/TSX source remains unsupported with explicit coverage; mixed Java,
  ignored/configuration-only sources, affected consumers and strict policy are
  covered by isolated tests.
- Selected Spring/Quarkus database configuration respects reviewed profiles and
  explicit environment inputs. Inactive defaults cannot establish selected sharing;
  conflicts/omitted values retain gaps and credentials are excluded from evidence.
- Runtime schema 2 records checked source/build/listener identity and retained
  invalidation. Ignored snapshots cannot borrow parent Git identity. An unchanged
  eight-case Spring/Quarkus pilot at `54d2019` retained 24 matching fixed witnesses.
  All 24 generated fuzz trials remain `failed_tests`; collection success does not
  make them passing tests. These observations are separate from static analysis.
- The owned serializer matrix (retired historical path
  `tests/fixtures/runtime/serializer-witnesses/README.md`)
  matched 26 reviewed cases per pinned Jackson version, 2.14.2 and 2.16.1. This is
  plain default-mapper evidence, not proof of arbitrary framework configuration.
- Explicit Spring entity/media and bounded synchronous exchange calls preserve
  source qualification, conservative conversion gaps and portable graph evidence.
- Ordinary bean properties, directional aliases/access, and declared-contract
  presence/null policy use strict typed facts. Conditional risks warn; supported
  exact contradictions can error. Unknown serializers/dialects/reference siblings,
  custom creators and version-dependent record setters retain uncertainty.
- The original ten wire source cases and structural labels are preserved. Their
  presence extension retains four matched structural observations and compatible
  controls; generated null/presence guesses do not become findings. Separate
  declared-contract tests cover potential policy warnings.

## Remaining bounds

Preparation schema 29 requires regenerated bundles; pillar reports remain schema 4.
The source-only bare-DTO Spring request-media miss remains unresolved: closed runtime
classpath/default conversion and neutral-interceptor evidence need their own bounded
model. Inherited clients, richer URLs/queries/server selections, broader topology,
Kafka payloads, source-bound unary gRPC, storage/Maven ownership and full evaluation
remain tracked by roadmap #35. Issue #60 still needs its separate extraction and
comparison measurements. This publication does not claim representative accuracy,
complete cross-service correctness, runtime mapper proof or energy/security scores.
Static analysis never runs target applications. Dynamic witnesses execute only
owned evaluation fixtures. Security and energy remain NOT_IMPLEMENTED/null.
