#!/bin/sh
set -eu
n=${ITERATIONS:-3000000}
[ "$SIDE" = candidate ] && n=$((n * 3 / 2))
docker compose -p energy-fixture -f "$(dirname "$0")/compose.yml" exec -T worker \
  sh -c "i=0; while [ \$i -lt $n ]; do i=\$((i + 1)); done"
