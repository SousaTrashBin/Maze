#!/bin/sh
# Unmeasured: lay out the fio file and run the client once, so the workload measures only steady I/O.
set -eu
dc() { docker compose -p energy-calibration -f "$(dirname "$0")/compose.yml" exec -T "$@"; }
dc disk sh -c 'dd if=/dev/urandom of=/data/cal bs=1M count=1024 conv=fsync status=none'
dc net-client iperf3 --client net-server --bytes 1G > /dev/null
