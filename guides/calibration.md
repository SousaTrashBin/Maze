# Calibration (experimental)

This guide belongs to the earlier energy experiment. The newer approach is described in
[Energy (planned)](../README.md#energy-planned).

Without calibration, MAZE reports how much work a change adds. A calibration profile lets it also
estimate the CPU change and, when a power sensor was used, the energy change.

## 1. Describe your test traffic

Save the number of requests your workload sends as `.maze/workload-mix.json`:

```json
{
  "requests": {
    "orders GET /orders/{id}": 240,
    "orders POST /orders": 120
  },
  "databases": {"orders-db": ["orders"]}
}
```

Each request is `service METHOD /route`. `databases` lists each database container and the services
that use it.

## 2. Add the button

Save this as `.github/workflows/maze-calibrate.yml` and change the commands:

```yaml
name: MAZE calibration
on: workflow_dispatch
permissions:
  contents: read
jobs:
  calibrate:
    uses: SousaTrashBin/Maze/.github/workflows/calibrate.yml@main
    with:
      up: docker compose -p shop up -d --wait
      workload: ./run-tests.sh
      down: docker compose -p shop down -v
      compose-project: shop
```

Open **Actions → MAZE calibration → Run workflow**. Run it on your default branch. The profile is
kept for 90 days.

| Input | Default | Meaning |
| --- | --- | --- |
| `up`, `workload`, `down` | required | Start the application, send the traffic, stop it |
| `compose-project` | required | Docker Compose project whose containers are measured |
| `setup`, `prepare` | none | Build once; warm up before each measurement |
| `mix` | `.maze/workload-mix.json` | Request counts |
| `target` | `.` | Application folder |
| `pairs` | `3` | Repetitions |
| `meter` | `none` | `rapl` also measures energy |
| `runner` | `"ubuntu-latest"` | JSON label or list of labels, such as `["self-hosted","Linux"]` |

## 3. Use it in checks

Let the [check workflow](github-action.md) read the newest profile:

```yaml
permissions:
  contents: read
  actions: read
```

Only a successful calibration of the default branch is used. A missing or unsuitable profile never
fails a check.

## Limits

- The request counts must match what the workload really sends.
- One workload may not separate every kind of work. Calibration then fails with a reason.
- Estimates are valid only for a similar computer and workload. Calibrate again after 14 days or
  large changes.
- Never use a self-hosted runner for pull requests of a public repository.
