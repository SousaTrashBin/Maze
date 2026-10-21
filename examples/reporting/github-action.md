# GitHub Action

MAZE's composite action installs its runtime tooling, analyzes an existing Git
checkout, publishes the gate and pillar summaries, uploads reports, and fails when
the pipeline is blocked or integration/publication fails. It never runs the target
application, application tests, or its Maven/Gradle lifecycle.

The initial supported runner target is **GitHub-hosted Ubuntu 24.04 x86-64 on
github.com**. The consumer smoke workflow covers native/research analysis,
strict-policy rejection, startup diagnostics, and repeated invocations. Hosted
success has not yet been observed; local tests do not validate GitHub's action or
artifact services. No release tag is published by this change.

## Minimal workflow

Replace `MAZE_COMMIT_SHA` with the reviewed, full MAZE commit containing the action.
The action reference pins both MAZE and its integration code. The setup actions
are also pinned, and analyzer downloads are checksum-locked.

```yaml
name: MAZE
on: [push, pull_request]
permissions:
  contents: read
jobs:
  analyze:
    runs-on: ubuntu-24.04
    timeout-minutes: 30
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - id: maze
        uses: SousaTrashBin/Maze@MAZE_COMMIT_SHA
        with:
          target: .
          deployment-context: maze-context.json
```

`maze-context.json` denotes your reviewed deployment manifest, relative to the
target. Omit this input when it is unnecessary, or supply `generate-openapi` when
using an explicit generation manifest. Research mode needs sufficient reviewed
provider inputs; the action does not guess profiles, configuration, or prefixes.
See [deployment selections](../deployment/README.md) and
[generation inputs](../openapi/README.md). Missing selections preserve coverage
limits and can block acceptance. Native mode is an explicit alternative, with its
existing coverage limits; it is not selected automatically after an engine fails.

Source changes must be committed: tracked modifications are rejected. Existing
untracked/ignored static inputs may be supplied and remain part of the source/input
fingerprints. Keep all participating services under the selected target. The action
does not assemble applications from multiple repositories or calculate changed-file
scopes. Output and tooling stay outside the application checkout.

## Revision and baseline selection

MAZE scans the checkout supplied by the caller and records its actual `HEAD`.
On pull requests, the default checkout normally selects GitHub's merge commit.
To scan the PR head instead, select it in the checkout step:

```yaml
with:
  ref: ${{ github.event.pull_request.head.sha }}
  persist-credentials: false
```

Baseline comparison is disabled by default. In a PR workflow, add:

```yaml
with:
  target: .
  baseline-ref: pr-base
  deployment-context: maze-context.json
```

`pr-base` resolves the event's base SHA; it fails outside a PR event. For push or
manually triggered workflows, provide a full lowercase commit SHA instead. Branch
names and tags are not accepted. The baseline must belong to the workflow repository
and contain the same target-relative directory. A selected baseline that cannot be
fetched is an integration failure, never silently omitted.

The action fetches the baseline using `github.token` and an isolated bare repository,
then creates a detached temporary worktree. It works with shallow candidate
checkouts, leaves their refs/shallow history unchanged, disables Git hooks, and
removes the temporary worktree during publication. Credentials are not persisted.
Only `contents: read` is required; no PR write permission or additional secret is
needed. Normal fork-PR workflow approval rules still apply. Use `pull_request`;
do not run untrusted PR sources under privileged `pull_request_target` workflows.

For a baseline already present in a clean Git checkout, use `baseline-path` instead
of `baseline-ref`. It is relative to the workspace (absolute paths are accepted).
MAZE reads that directory without fetching or removing it. `baseline-revision`
records the containing checkout's actual HEAD; baseline contents have their own
fingerprint. For vendored corpora this is the corpus commit, while upstream sample
revisions remain separate provenance. The two baseline inputs are mutually exclusive.

## Inputs

| Input | Default | Meaning |
| --- | --- | --- |
| `target` | `.` | Application directory relative to the workspace; absolute paths are also accepted |
| `sample` | `application` | Report identifier: lowercase letters, digits and hyphens; starts with a letter or digit |
| `baseline-ref` | empty | `pr-base` or full commit SHA in the workflow repository |
| `baseline-path` | empty | Existing baseline directory in a clean Git checkout; excludes `baseline-ref` |
| `deployment-context` | empty | Reviewed deployment manifest |
| `java-dependencies` | empty | Java source/JAR dependency manifest |
| `generate-openapi` | empty | Explicit provider-generation manifest |
| `baseline-generate-openapi` | empty | Generation manifest relative to the selected baseline; requires baseline sources |
| `extraction-mode` | `research` | `research` or `native` |
| `contract-source` | `auto` | `auto`, `declared`, or `generated` |
| `chain-length` | `4` | Chain threshold, at least 2 |
| `hub-degree` | `5` | Positive hub threshold |
| `include-supporting-checks` | `false` | Add four supporting checks |
| `require-complete-coverage` | `false` | Also reject logical skips and coverage gaps |
| `cache` | `true` | Restore/save verified analyzer downloads and uv dependencies |

Manifest paths are relative to and must resolve inside the target. Boolean inputs
accept `true` or `false`. Inputs map to the existing CLI settings; there is no
separate central configuration file or free-form shell argument input.

Strict coverage uses the existing policy. Without a usable baseline, contract
comparison skips can block strict runs. Warnings alone do not block the default
gate, while errors and incomplete analysis do. Security and energy remain
`NOT_IMPLEMENTED` with null metrics; their placeholders do not independently
block the default logical-only policy.

## Outputs and reports

| Output | Meaning |
| --- | --- |
| `reports-path` | Absolute report/diagnostic directory for subsequent steps in this job |
| `artifact-name` | Unique artifact name for this invocation |
| `artifact-id` | Uploaded artifact ID for exact collection across retries; empty if upload failed |
| `source-revision` | Actual candidate `HEAD`, empty if source selection failed |
| `baseline-revision` | Selected baseline SHA, empty when unused or selection failed |
| `analysis-complete` | `true` when logical analysis finished with a valid `PASSED` or `FAILED` report |
| `coverage-complete` | `true` only when logical coverage has no skips or gaps |
| `gate-allowed` | `true` only when a verified accepting decision was produced |

Boolean outputs are strings. Completion, coverage and acceptance are independent:
a completed scan can contain errors, and an accepting default gate can have partial
coverage. Setup/startup failures produce false outcome outputs and diagnostics,
without inventing pillar reports.

The workflow summary starts with revision/setup context and the gate decision,
then logical evidence and the unimplemented pillars. Full Markdown, JSON, saved
views and logs are uploaded with **14-day retention**. Report artifacts can contain
source excerpts, so their visibility follows the repository's artifact permissions.
Each invocation uses a separate directory and artifact name.

Publication runs after ordinary setup/analysis failures. Missing required reports,
decision/exit mismatches and upload failures fail the action. Outputs describe the
analysis decision; `gate-allowed=true` does not imply that artifact upload succeeded.
Use `if: always()` on subsequent diagnostic steps. Runner termination or forced
cancellation can prevent final publication and cleanup.

## Runtime setup and caching

The action uses Python 3.13, uv 0.12.19 and Temurin JDK 21. Runtime setup installs
Semgrep, JavaParser, oasdiff, Buf, Code2DFD, AutoOAS and SmallRye, omitting contributor
dependencies, microFreshener and SmallRye test fixture JARs. Helpers and analyzer
environments are rebuilt; their installed identities are verified at invocation.
The artifact's toolchain catalogue records pinned versions, not which engines ran.

For local runtime-only use:

```bash
make setup-runtime
```

`make setup` retains the complete contributor/test/pilot installation. Use it again
before running the full suite after a runtime-only setup.

Analyzer downloads use a content-addressed cache and are checked against the
committed SHA-256 on every cache read. Corrupt entries are replaced; a replacement
with an invalid checksum fails setup. uv handles Python dependency caching. No
compiled installations, preparations or analysis reports are cached. `cache: 'false'`
disables action cache restoration/saving and analyzer download-cache use.

The installer also accepts an explicit local download cache:

```bash
uv run --locked --no-sync python -m scripts.setup_tools \
  --profile runtime --download-cache /path/to/downloads
```

Cache checks prove consistency with the pins; they do not authenticate analysis
results or establish source/bytecode correspondence. Existing staged CLI use and
the [preparation transfer rules](README.md#separate-pipeline-jobs) remain available.

Generated baseline contracts retain their own source, selection, tool and operation
witness identities in preparation schema 26. They remain separate from declared
baseline documents. Changing baseline sources or generation inputs requires fresh
preparation; a baseline source snapshot alone does not establish an API comparison.

Self-hosted callers must give observation/download/collection stages fresh output
directories as well as using the action's isolated report directory. Failed scans
retain diagnostics; stale files from a previous invocation are not usable evidence.
