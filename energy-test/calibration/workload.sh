#!/bin/sh
set -eu
scale=1
[ "$SIDE" = candidate ] && scale=2
dc() { docker compose -p energy-calibration -f "$(dirname "$0")/compose.yml" exec -T "$@"; }
disk() {  # disk <block bytes> <operations>: random reads and writes per scale, bypassing the page cache
  # io_size, unlike number_ios, keeps going past one pass over the file. prepare.sh creates the file.
  dc disk fio --name=cal --filename=/data/cal --size=1g --rw=randrw --rwmixread=50 --direct=1 \
    --ioengine=psync --bs="$1" --io_size=$(( $2 * scale * $1 )) --output-format=terse > /dev/null
}
case ${CAL_KIND:?cpu, net, disk4k or disk64k} in
  cpu) dc cpu stress-ng --cpu 2 --cpu-method int64 --cpu-ops $(( ${CAL_CPU_OPS:-100000} * scale )) --quiet ;;
  net) dc net-client iperf3 --client net-server --bytes $(( ${CAL_NET_GB:-40} * scale ))G > /dev/null ;;
  disk4k) disk 4096 150000 ;;
  disk64k) disk 65536 40000 ;;
  *) echo "Unknown CAL_KIND=$CAL_KIND" >&2; exit 1 ;;
esac
