# Run concrete reports for formatting feedback

Run from the MAZE repository root. These are synthetic fixtures, analyzed with real
MAZE tooling. Copy them outside `tests/` once because Semgrep excludes test paths.
No new CLI options are required.

```bash
uv run python - <<'PY'
from pathlib import Path
from shutil import copytree
root = Path('/tmp/maze-format-feedback')
copytree('tests/fixtures/labeled', root, dirs_exist_ok=True)
copytree('examples/reporting/sqlite', root / 'sqlite', dirs_exist_ok=True)
copytree('tests/fixtures/microservices', root / 'openapi', dirs_exist_ok=True)
(root / 'openapi/orders/src/main/resources/openapi.yaml').write_text('openapi: 3.0.3\ninfo: {title: Orders, version: 2.0.0}\npaths: {}\n')
PY
```

Each following line is an independent command. Errors may return exit code 1;
that is the existing finding outcome. Color follows the terminal and `NO_COLOR`.

```bash
# REST request disagreement
uv run python main.py --target /tmp/maze-format-feedback/cross-service/quarkus-request-dto-mismatch --contract

# REST response disagreement
uv run python main.py --target /tmp/maze-format-feedback/cross-service/quarkus-rest-mixed-response --contract

# gRPC schema disagreement
uv run python main.py --target /tmp/maze-format-feedback/grpc-broken --contract

# OpenAPI evolution: removed operation
uv run python main.py --target /tmp/maze-format-feedback/openapi --baseline tests/fixtures/openapi/baseline --contract

# Shared JDBC database
uv run python main.py --target /tmp/maze-format-feedback/cross-service/database-shared --infra

# Shared SQLite database, including Compose source lines
uv run python main.py --target /tmp/maze-format-feedback/sqlite --infra

# Dependency cycle
uv run python main.py --target /tmp/maze-format-feedback/cross-service/http-topology-cycle --graph

# Chain and hub warnings with low thresholds
uv run python main.py --target /tmp/maze-format-feedback/cross-service/http-topology-cycle --graph --chain-length 2 --hub-degree 1

# Incomplete coverage: overview
uv run python main.py --target /tmp/maze-format-feedback/cross-service/rest-unresolved-response --contract

# Incomplete coverage: full details
uv run python main.py --target /tmp/maze-format-feedback/cross-service/rest-unresolved-response --contract --view detailed

# Original messages and check diagnostics
uv run python main.py --target /tmp/maze-format-feedback/grpc-broken --contract --view debug

# Clean result in the checked scope
uv run python main.py --target /tmp/maze-format-feedback/cross-service/spring-rest-clean --contract

# Analyzer failure: hide Semgrep for this command only
PATH=/usr/bin:/bin .venv/bin/python main.py --target /tmp/maze-format-feedback/cross-service/database-shared --infra
```

The original CLI selects groups; a command may also show other checks from that
group. Overview retains a brief partial-analysis notice and visible analyzer failures. Skipped-check reasons remain in detailed/debug.
Coverage explanations, locations and analyzer notes appear only in detailed/debug.

For separate security/energy placeholder reports, prepare once:

```bash
uv run python -m orchestrator.pipeline prepare --target /tmp/maze-format-feedback/cross-service/spring-rest-clean --output /tmp/maze-format-feedback/prepared
```

Then run each pillar independently:

```bash
# Security: NOT_IMPLEMENTED, null metrics
uv run python -m orchestrator.pipeline analyze --target /tmp/maze-format-feedback/cross-service/spring-rest-clean --prepared /tmp/maze-format-feedback/prepared --pillar security --output /tmp/maze-format-feedback/security-report

# Energy: NOT_IMPLEMENTED, null metrics
uv run python -m orchestrator.pipeline analyze --target /tmp/maze-format-feedback/cross-service/spring-rest-clean --prepared /tmp/maze-format-feedback/prepared --pillar energy --output /tmp/maze-format-feedback/energy-report
```

To generate native Markdown/CI summaries and all three text views:

```bash
uv run python -m orchestrator.pipeline run --target /tmp/maze-format-feedback/openapi --baseline tests/fixtures/openapi/baseline --output /tmp/maze-format-feedback/reports
```

Review `/tmp/maze-format-feedback/reports/logical/summary.md`; full evidence is in
`report.json`, `detailed.txt` and `debug.txt` in the same directory.
