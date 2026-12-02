# Deployment contexts

MAZE uses one Compose or Kubernetes context when the choice is clear. It never merges alternatives
or starts containers. When several exist, choose one with a manifest in the target:

```bash
uv run --locked --no-sync python -m orchestrator.pipeline run \
  --target /path/to/services \
  --deployment-context maze-deployment.json \
  --output /tmp/maze-reports
```

The manifest lists deployment files, service folders, framework, profile, configuration files,
environment overrides and routes. Every path must be inside the target. Do not put credentials in
it.

Example:

```json
{
  "schema_version": 3,
  "name": "reviewed-deployment",
  "sources": ["compose.yaml"],
  "compose_files": ["compose.yaml"],
  "services": [{
    "root": "payments",
    "framework": "spring",
    "profile": "prod",
    "config_files": ["payments/src/main/resources/application.properties"],
    "environment": {}
  }],
  "routes": []
}
```

- Configuration values are not copied wholesale into reports.
- Unknown remote configuration, unresolved placeholders and ambiguous profiles stay uncertain.
  Remote Config Servers are not contacted.
- Routes, startup order and storage links do not count as application calls.
- Declared configuration does not prove what happens at runtime.
