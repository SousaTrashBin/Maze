# Energy test (experimental)

These tools belong to the earlier energy experiment. The newer approach is described in
[Energy (planned)](../README.md#energy-planned).

Runs your own tests against a running application and measures CPU time and, on Linux computers
with a supported sensor, CPU energy. MAZE's normal checks never run your code; these tools do.

Use them in two ways:

- **Calibrate:** [calibrate.yml](../.github/workflows/calibrate.yml) makes a profile that lets MAZE
  estimate CPU and energy changes. See [Calibration](../guides/calibration.md).
- **Compare:** the action measures a baseline and a candidate.

## Compare two versions

```yaml
- uses: SousaTrashBin/Maze/energy-test@main
  with:
    setup: ./build-images.sh "$SIDE"
    up: docker compose -p shop up -d --wait
    prepare: ./warmup.sh
    workload: ./run-tests.sh
    down: docker compose -p shop down -v
    compose-project: shop
    evidence: ${{ runner.temp }}/energy
```

Commands run from the workspace with `SIDE` (`baseline` or `candidate`) and `LEG_DIR` set. The
workload must do the same work on both sides and exit with an error when it fails.

Each run starts a fresh stack, prepares it, measures the workload, measures an idle period and stops
the stack. Pairs alternate which side runs first. `report.json` keeps every measurement.

## Meters

| Meter | Measures | Needs |
| --- | --- | --- |
| `none` | CPU time of each container | Linux and Docker; GitHub's own runners work |
| `rapl` | CPU package energy, and memory where available | A self-hosted Linux computer that lets the runner read `/sys/class/powercap` |

The sensor counts everything on the computer, so keep it quiet while measuring. To let a runner
read it:

```bash
sudo groupadd -f powercap && sudo usermod -aG powercap "$RUNNER_USER"
echo 'SUBSYSTEM=="powercap", KERNEL=="intel-rapl:*", RUN+="/bin/chgrp powercap /sys%p/energy_uj", RUN+="/bin/chmod 0440 /sys%p/energy_uj"' |
  sudo tee /etc/udev/rules.d/70-powercap-rapl.rules
sudo udevadm control --reload && sudo udevadm trigger --subsystem-match=powercap --action=add
sudo systemctl restart 'actions.runner.*'
```

Runs on one computer take turns through `/run/lock/maze-host.lock` (`ENERGY_HOST_LOCK`).

## Read the results carefully

- Run an unchanged pair first. Its difference is the noise on your computer.
- Energy is withheld when idle power differs by more than 10% between the two sides.
- Optional `perf` counts instructions, and `sample-resources` records memory, disk and network use.
- [campaign.py](campaign.py) checks whether known changes stand out from noise over many pairs.
- [fit.py](fit.py) and [calibration/run.sh](calibration/run.sh) fit a simple power model of one host.

## Tests

```bash
make energy
```
