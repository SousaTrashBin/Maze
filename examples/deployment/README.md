# Static deployment context

Source analysis remains available when deployment declarations are ambiguous. MAZE may enrich it with one unambiguous Compose/Kubernetes context; it never merges alternative deployments silently or starts containers.

For explicit selection use an existing source-local context manifest:

```sh
uv run --locked --no-sync python -m orchestrator.pipeline run \
  --target /path/to/services \
  --deployment-context maze-deployment.json \
  --output /tmp/maze-reports
```

The manifest names source-local deployment files, service roots, framework/profile, configuration files, explicit environment overrides and routes. It is captured with the checkout. Paths must remain inside that checkout; malformed explicit selection is an input error. Keep credentials out of manually authored manifests.

Example using the existing schema:

```json
{
  "schema_version": 2,
  "name": "reviewed-deployment",
  "sources": ["deployment.yaml"],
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

Configuration values are transient model inputs and are not serialized wholesale into reports. Unknown remote configuration, unresolved placeholders, competing aliases, unsupported imports or ambiguous profiles retain uncertainty. No remote Config Server materialization occurs.

Routes and mounted configuration are static evidence. Gateway routing, startup order and storage bindings remain distinct from application-call graph edges. Missing source ownership cannot establish an application dependency. Declared configuration does not guarantee runtime activation.

There are no prepare/analyze replay commands, scenario matrices, target-build options or generated application source stages. Baseline checkouts are captured independently through `--baseline`.
