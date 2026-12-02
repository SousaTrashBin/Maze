# Contributing

You need Python 3.13+, [uv](https://docs.astral.sh/uv/), JDK 21+ and
[actionlint](https://github.com/rhysd/actionlint).

```bash
make setup
make check
```

- Open an issue before a large change.
- Keep pull requests small and add a test for new behavior.
- MAZE must never build or run the application it analyzes.
- Report what MAZE cannot analyze as a coverage gap.

See [Architecture](guides/development.md) for the code layout. Report security problems through
[SECURITY.md](SECURITY.md).
