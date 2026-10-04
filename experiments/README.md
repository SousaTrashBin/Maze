# Archived experiments

`legacy_tests/` preserves the previous ad-hoc scripts, fixture/output files and replaced
regression suites. Python filenames now use `experiment_` so test runners do not collect
them. Some scripts use machine-specific paths, change the working directory or write
outside this repository; inspect a script before running it manually.

The supported automated suite lives in `tests/`. Run it from the project root:

```bash
uv run python -m unittest discover -v
```
