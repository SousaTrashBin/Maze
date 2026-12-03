#!/usr/bin/env bash
set -Eeuo pipefail
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
evidence=${1:?Absolute evidence directory}
compose="docker compose -p energy-calibration -f $here/compose.yml"
export ENERGY_SETUP="$compose build -q" ENERGY_UP="$compose up -d --wait" ENERGY_PREPARE="$here/prepare.sh" \
  ENERGY_WORKLOAD="$here/workload.sh" ENERGY_DOWN="$compose down -v" ENERGY_PROJECT=energy-calibration \
  ENERGY_PAIRS=${2:-2} ENERGY_METER=${ENERGY_METER:-rapl} ENERGY_PERF=${ENERGY_PERF:-/usr/bin/perf} \
  ENERGY_SAMPLE_RESOURCES=1
for kind in cpu net disk4k disk64k; do
  CAL_KIND=$kind ENERGY_EVIDENCE="$evidence/$kind" "$here/../run.sh" < /dev/null
done
python3 "$here/../fit.py" "$evidence"/{cpu,net,disk4k,disk64k} > "$evidence/fit.json"
