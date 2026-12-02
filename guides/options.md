# Command options

```bash
uv run --locked --no-sync python -m orchestrator.pipeline run --target /path/to/application
```

| Option | Default | Effect |
| --- | --- | --- |
| `--target PATH` | required | Application checkout to analyze |
| `--baseline PATH` | none | Existing baseline checkout for evolution checks |
| `--energy-calibration PATH` | none | Benchmark calibration profile for relative impact estimates |
| `--deployment-context PATH` | auto | Select one deployment context when several exist |
| `--output PATH` | temporary folder | Fresh report folder outside both checkouts |
| `--view` | `overview` | `overview`, `detailed` or `debug` |
| `--policy-mode` | `enforce` | `report` publishes the decision without failing on findings |
| `--require-complete-coverage` | off | Also block on coverage gaps and skipped checks |
| `--chain-length N`, `--hub-degree N` | 4, 5 | Graph thresholds |

See [Reports](reports.md) for the files each run writes.
