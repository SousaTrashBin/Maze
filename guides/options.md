# Command options

```bash
uv run --locked --no-sync python -m orchestrator.pipeline run --target /path/to/application
```

| Option | Default | Effect |
| --- | --- | --- |
| `--target PATH` | required | Application checkout to analyze |
| `--baseline PATH` | none | Existing, non-overlapping baseline checkout for evolution checks |
| `--energy-calibration PATH` | none | Benchmark calibration profile for relative impact estimates |
| `--deployment-context PATH` | auto | Select a context by its path relative to the target, with the same relative path in the baseline |
| `--output PATH` | temporary folder | Fresh report folder outside both checkouts |
| `--view` | `overview` | `overview`, `detailed` or `debug` |
| `--policy-mode` | `enforce` | `report` publishes the decision without failing on findings |
| `--require-complete-coverage` | off | Fail on coverage gaps and skipped checks in either policy mode |
| `--chain-length N`, `--hub-degree N` | 4, 5 | Graph thresholds |

See [Reports](reports.md) for the files each run writes.
