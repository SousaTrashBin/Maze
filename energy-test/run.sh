#!/usr/bin/env bash
set -Eeuo pipefail
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
log_step() { printf '[energy-test] %s\n' "$*"; }
_open_group=0
group_start() {
  if [[ ${GITHUB_ACTIONS:-} == true ]]; then
    _open_group=1
    printf '::group::%s\n' "$1"
  else
    printf '\n=== %s ===\n' "$1"
  fi
}
group_end() {
  if (( _open_group )) && [[ ${GITHUB_ACTIONS:-} == true ]]; then
    _open_group=0
    printf '::endgroup::\n'
  fi
}
run_logged() {
  local label=$1 logfile=$2
  shift 2
  if ! "$@" > "$logfile" 2>&1; then
    echo "[energy-test] FAILED during: $label (log: $logfile)" >&2
    tail -n 30 "$logfile" >&2 || true
    return 1
  fi
}
: "${ENERGY_SETUP:?}" "${ENERGY_UP:?}" "${ENERGY_DOWN:?}" "${ENERGY_WORKLOAD:?}" "${ENERGY_PROJECT:?}"
prepare=${ENERGY_PREPARE:-true}
evidence=${ENERGY_EVIDENCE:?Absolute evidence directory}
pairs=${ENERGY_PAIRS:-1}
first=${ENERGY_FIRST_PAIR:-1}
meter=${ENERGY_METER:-none}
cooldown=${ENERGY_COOLDOWN_SECONDS:-0}
case ${ENERGY_SAMPLE_RESOURCES:-false} in
  0|false|'') sample_resources=0 ;;
  1|true) sample_resources=1 ;;
  *) echo "ENERGY_SAMPLE_RESOURCES must be true/false or 1/0; got '${ENERGY_SAMPLE_RESOURCES}'." >&2; exit 1 ;;
esac
[[ $evidence == /* && $pairs =~ ^[1-9][0-9]*$ && $first =~ ^[1-9][0-9]*$ ]]
[[ -z ${ENERGY_IDLE_SECONDS:-} || $ENERGY_IDLE_SECONDS =~ ^[1-9][0-9]*$ ]]
[[ $cooldown =~ ^[0-9]+$ ]]
[[ $meter == none || $meter == rapl ]]
baseline_rev=${ENERGY_BASELINE_REVISION:-}
candidate_rev=${ENERGY_CANDIDATE_REVISION:-}
[[ -z $baseline_rev || $baseline_rev =~ ^[0-9a-f]{40}$ ]] || { echo "ENERGY_BASELINE_REVISION must be a 40-char hex SHA." >&2; exit 1; }
[[ -z $candidate_rev || $candidate_rev =~ ^[0-9a-f]{40}$ ]] || { echo "ENERGY_CANDIDATE_REVISION must be a 40-char hex SHA." >&2; exit 1; }
# Keep the harness itself (samplers, perf, this script) off the measured cores; children inherit it.
if [[ -n ${ENERGY_HARNESS_CPUS:-} ]]; then taskset -acp "$ENERGY_HARNESS_CPUS" $$ > /dev/null; fi
# Read CPU-package counters plus DRAM subzones when present.
# Measure under an exclusive host lock. Also wait for CI jobs that do not take the lock.
rapl_zones=() rapl_zone_names=() rapl_scope=cpu-package
if [[ $meter == rapl ]]; then
  for zone in /sys/class/powercap/intel-rapl:[0-9]*; do
    if [[ $zone != *:*:* && -e $zone ]]; then
      zname=$(cat "$zone/name" 2>/dev/null || true)
      if [[ $zname == package-* ]]; then
        rapl_zones+=("$zone")
        rapl_zone_names+=("$zname")
      fi
    fi
  done
  for zone in /sys/class/powercap/intel-rapl:[0-9]*:[0-9]*; do
    if [[ -e $zone && $(cat "$zone/name" 2>/dev/null || true) == dram ]]; then
      parent=${zone%:*}
      pname=$(cat "$parent/name" 2>/dev/null || basename "$parent")
      rapl_zones+=("$zone")
      rapl_zone_names+=("${pname}:dram")
      rapl_scope=cpu-package+dram
    fi
  done
  if (( ${#rapl_zones[@]} == 0 )) || ! cat "${rapl_zones[@]/%//energy_uj}" > /dev/null 2>&1; then
    echo "meter=rapl needs readable /sys/class/powercap/intel-rapl:N/energy_uj (root-only by default since" \
      "Linux 5.10; grant the runner user read access, for example with a udev rule)." >&2
    exit 1
  fi
fi
perf=${ENERGY_PERF:-}
if [[ -n $perf ]] && ! "$perf" stat -a -e instructions,cycles -- true > /dev/null 2>&1; then
  echo "perf=$perf cannot count system-wide hardware events: run as root or set kernel.perf_event_paranoid<=0" \
    "or grant the versioned /usr/lib/linux-tools/*/perf binary cap_perfmon." >&2
  exit 1
fi
if [[ -n $(ls -A "$evidence" 2>/dev/null) ]]; then
  echo "ENERGY_EVIDENCE must be a new or empty directory: $evidence" >&2
  exit 1
fi
mkdir -p "$evidence"
# Other CI runners on the host take this lock shared around their steps; the energy run holds it
# exclusively. Jobs that do not take the lock (for example inside composite actions) are awaited.
host_lock=${ENERGY_HOST_LOCK:-/run/lock/maze-host.lock}
[[ -e $host_lock ]] || (umask 0 && : >> "$host_lock")
exec 8<"$host_lock"
# Wait once, before locking: a job blocked on this lock keeps its worker alive while we hold it.
other_jobs() {
  ps -eo uid=,args= | awk -v me="$(id -u)" '$1 != me && /Runner\.Worker/ {found = 1} END {exit !found}'
}
# Bounded: a host that stays busy fails the run with a reason instead of hitting the job timeout.
waited=0
while other_jobs; do
  if (( waited >= ${ENERGY_WAIT_SECONDS:-3600} )); then
    echo "Another CI runner on this host stayed busy for ${waited}s; not measuring." >&2
    exit 1
  fi
  (( waited % 300 == 0 )) && echo "Waiting for other CI jobs on this host to finish (${waited}s)." >&2
  sleep 20
  waited=$((waited + 20))
done
flock 8

pkg_temp_c() {
  local f val
  for f in /sys/class/thermal/thermal_zone*/type; do
    [[ -r $f && $(cat "$f" 2>/dev/null) == x86_pkg_temp ]] || continue
    val=$(cat "${f%/type}/temp" 2>/dev/null || true)
    if [[ $val =~ ^-?[0-9]+$ ]]; then awk -v v="$val" 'BEGIN {printf "%.1f", v / 1000}'; return; fi
  done
  for f in /sys/class/hwmon/hwmon*/name; do
    [[ -r $f ]] || continue
    case $(cat "$f" 2>/dev/null || true) in
      coretemp|k10temp|zenpower)
        val=$(cat "${f%/name}/temp1_input" 2>/dev/null || true)
        if [[ $val =~ ^-?[0-9]+$ ]]; then awk -v v="$val" 'BEGIN {printf "%.1f", v / 1000}'; return; fi
        ;;
    esac
  done
  echo null
}

host_governor() {
  cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor 2>/dev/null || echo unknown
}

host_turbo_disabled() {
  if [[ -r /sys/devices/system/cpu/intel_pstate/no_turbo ]]; then
    [[ $(cat /sys/devices/system/cpu/intel_pstate/no_turbo 2>/dev/null) == 1 ]] && echo true || echo false
  elif [[ -r /sys/devices/system/cpu/cpufreq/boost ]]; then
    [[ $(cat /sys/devices/system/cpu/cpufreq/boost 2>/dev/null) == 0 ]] && echo true || echo false
  else
    echo null
  fi
}

run() { (cd "$GITHUB_WORKSPACE_DIR" && bash -Eeuo pipefail -c "$1"); }

containers() { docker ps -q --filter "label=com.docker.compose.project=$ENERGY_PROJECT" | sort; }
service() { docker inspect -f '{{index .Config.Labels "com.docker.compose.service"}}' "$1"; }

cgroup_file() {
  local full pid group
  # Match the host cgroup to the container. Docker Desktop can report foreign PIDs.
  # the container: a Docker daemon in another namespace (Docker Desktop) reports foreign PIDs.
  read -r full pid < <(docker inspect -f '{{.Id}} {{.State.Pid}}' "$1")
  group=$(awk -F: '$1 == "0" {print $3}' "/proc/$pid/cgroup" 2>/dev/null || true)
  if [[ $group == *"$full"* && -r /sys/fs/cgroup$group/cpu.stat ]]; then echo "/sys/fs/cgroup$group/cpu.stat"; fi
}

cpu() {
  local id file usage
  containers | while read -r id; do
    file=$(cgroup_file "$id")
    if [[ -n $file ]]; then
      usage=$(awk '$1 == "usage_usec" {print $2}' "$file")
    else
      usage=$(docker exec "$id" sh -c 'cat /sys/fs/cgroup/cpu.stat 2>/dev/null ||
        awk "{printf \"usage_usec %.0f\\n\", \$1 / 1000}" /sys/fs/cgroup/cpuacct/cpuacct.usage' |
        awk '$1 == "usage_usec" {print $2}')
    fi
    [[ $usage =~ ^[0-9]+$ ]]
    printf '%s\t%s\t%s\n' "$(service "$id")" "$id" "$usage"
  done > "$1"
  [[ -s $1 ]]
}

# Sample cumulative CPU so the same campaign can score shorter windows.
sample_cpu() {
  local id file files=() start k=0
  while read -r id; do
    file=$(cgroup_file "$id")
    if [[ -n $file ]]; then files+=("$file"); printf '%s\t%s\n' "$file" "$(service "$id")" >> "$1.services"; fi
  done < <(containers)
  (( ${#files[@]} )) || return 0
  until [[ -s $LEG_DIR/workload-start.ns ]]; do sleep 0.2; done
  start=$(< "$LEG_DIR/workload-start.ns")
  while :; do
    grep -H '^usage_usec ' "${files[@]}" | awk -v s=$((k * 10)) -F'\t' \
      'NR == FNR {name[$1] = $2; next} {sub(/:usage_usec /, "\t"); split($0, f, "\t"); print s "\t" name[f[1]] "\t" f[2]}' \
      "$1.services" - >> "$1"
    k=$((k + 1))
    sleep "$(awk -v ns=$((start + k * 10000000000 - $(date +%s%N))) 'BEGIN {printf "%.3f", (ns > 0 ? ns : 0) / 1e9}')"
  done
}

# 1 Hz RAPL counter snapshots during a metered window (handles multi-wrap and exposes mid-window spikes).
sample_rapl() {
  local out=$1 start=$2 k=1 i val now_ns offset
  while :; do
    sleep "$(awk -v ns=$((start + k * 1000000000 - $(date +%s%N))) 'BEGIN {printf "%.3f", (ns > 0 ? ns : 0) / 1e9}')"
    now_ns=$(date +%s%N)
    offset=$(awk -v ns=$((now_ns - start)) 'BEGIN {printf "%.3f", ns / 1e9}')
    for i in "${!rapl_zones[@]}"; do
      read -r val < "${rapl_zones[i]}/energy_uj"
      printf '%s\t%s\t%s\n' "$offset" "${rapl_zone_names[i]}" "$val"
    done >> "$out"
    k=$((k + 1))
  done
}

start_perf() {  # start_perf <out>: instructions and cycles per container until SIGINT
  local id file groups=()
  while read -r id; do
    file=$(cgroup_file "$id")
    if [[ -z $file ]]; then echo "perf needs every container's cgroup on the host; $id has none." >&2; return 1; fi
    file=${file#/sys/fs/cgroup/}
    groups+=("${file%/cpu.stat}")
    printf '%s\t%s\n' "${groups[-1]}" "$(service "$id")" >> "$1.services"
  done < <(containers)
  "$perf" stat -a -x $'\t' -e instructions,cycles --for-each-cgroup "$(IFS=,; echo "${groups[*]}")" -o "$1" &
  perf_pid=$!
}

measure() {  # measure <name> <command>: meter one window, record seconds and exit code
  local name=$1 command=$2 start status=0
  start=$(date +%s%N)
  if [[ $meter == rapl ]]; then
    local before after started elapsed zones_json i val
    local before_vals=() after_vals=()
    for i in "${!rapl_zones[@]}"; do
      read -r val < "${rapl_zones[i]}/energy_uj"
      before_vals+=("$val")
    done
    started=$(date +%s%N)
    for i in "${!rapl_zones[@]}"; do
      printf '0.000\t%s\t%s\n' "${rapl_zone_names[i]}" "${before_vals[i]}"
    done > "$LEG_DIR/$name-rapl-samples.tsv"
    sample_rapl "$LEG_DIR/$name-rapl-samples.tsv" "$started" &
    rapl_sampler=$!
    run "$command" || status=$?
    kill "$rapl_sampler" 2>/dev/null || true
    wait "$rapl_sampler" 2>/dev/null || true
    rapl_sampler=
    for i in "${!rapl_zones[@]}"; do
      read -r val < "${rapl_zones[i]}/energy_uj"
      after_vals+=("$val")
    done
    elapsed=$(awk -v ns=$(( $(date +%s%N) - started )) 'BEGIN {printf "%.3f", ns / 1e9}')
    for i in "${!rapl_zones[@]}"; do
      printf '%s\t%s\t%s\n' "$elapsed" "${rapl_zone_names[i]}" "${after_vals[i]}"
    done >> "$LEG_DIR/$name-rapl-samples.tsv"
    before=$(IFS=,; echo "${before_vals[*]}")
    after=$(IFS=,; echo "${after_vals[*]}")
    zones_json=$(printf '"%s",' "${rapl_zone_names[@]}")
    zones_json=${zones_json%,}
    printf '{"backend": "linux-rapl", "scope": "%s", "device": "%s", "zones": [%s], "before_uj": [%s], "after_uj": [%s], "max_uj": [%s], "elapsed_seconds": %s}\n' \
      "$rapl_scope" "$(hostname):${#rapl_zones[@]}" "$zones_json" "$before" "$after" \
      "$(cat "${rapl_zones[@]/%//max_energy_range_uj}" | paste -sd,)" "$elapsed" > "$LEG_DIR/$name-meter.json"
  else
    run "$command" || status=$?
  fi
  printf '{"seconds": %s, "exit_code": %s}\n' \
    "$(awk -v ns=$(( $(date +%s%N) - start )) 'BEGIN {printf "%.3f", ns / 1e9}')" "$status" > "$LEG_DIR/$name.json"
  return "$status"
}

leg() {
  export SIDE=$2 LEG_DIR="$evidence/pair-$1/$2"
  local side_label="baseline version"
  [[ $2 == baseline ]] || side_label="modified (candidate) version"
  mkdir -p "$LEG_DIR"
  resource_sampler= perf_pid= rapl_sampler=
  trap 'if [[ -n $rapl_sampler ]]; then kill "$rapl_sampler" 2>/dev/null || true; wait "$rapl_sampler" 2>/dev/null || true; fi; if [[ -n $perf_pid ]]; then kill -INT "$perf_pid" 2>/dev/null || true; fi; if [[ -n $resource_sampler ]]; then kill "$resource_sampler" 2>/dev/null || true; wait "$resource_sampler" 2>/dev/null || true; fi; run "$ENERGY_DOWN" > "$LEG_DIR/down.log" 2>&1 || true; group_end' EXIT

  group_start "Pair $1 — $side_label: starting & warming up"
  log_step "Starting stack ($side_label)..."
  run_logged "starting stack ($side_label)" "$LEG_DIR/up.log" run "$ENERGY_UP"
  log_step "Running warm-up / prepare ($side_label)..."
  run_logged "warm-up / prepare ($side_label)" "$LEG_DIR/prepare.log" run "$prepare"
  if (( sample_resources )); then
    python3 "$here/resources.py" --project "$ENERGY_PROJECT" --output "$LEG_DIR/resource-samples.jsonl" \
      > "$LEG_DIR/resource-sampler.log" 2>&1 & resource_sampler=$!
    for ((attempt=0; attempt<300; attempt++)); do
      [[ -e $LEG_DIR/resource-samples.ready ]] && break
      if ! kill -0 "$resource_sampler" 2>/dev/null; then
        wait "$resource_sampler"
        return 1
      fi
      sleep 0.2
    done
    if [[ ! -e $LEG_DIR/resource-samples.ready ]]; then
      echo 'Resource sampler did not become ready within 60 seconds.' >&2
      return 1
    fi
  fi
  group_end

  local temp_before temp_after temp_idle_after
  temp_before=$(pkg_temp_c)
  log_step "Pair $1 ($side_label): measuring workload window..."
  cpu "$LEG_DIR/cpu-workload-before.tsv"
  sample_cpu "$LEG_DIR/cpu-samples.tsv" & sampler=$!
  if [[ -n $perf ]]; then start_perf "$LEG_DIR/perf-workload.tsv"; fi
  status=0
  # The marker aligns the samples with the workload, which a meter may start seconds later.
  measure workload "date +%s%N > \"\$LEG_DIR/workload-start.ns\"; $ENERGY_WORKLOAD" > "$LEG_DIR/workload.log" 2>&1 || status=$?
  kill "$sampler" 2>/dev/null || true
  wait "$sampler" 2>/dev/null || true
  if [[ -n $perf_pid ]]; then
    kill -INT "$perf_pid"
    wait "$perf_pid" || true  # perf exits 130 on SIGINT; report.py validates the counts.
    perf_pid=
  fi
  cpu "$LEG_DIR/cpu-workload-after.tsv"
  temp_after=$(pkg_temp_c)
  if [[ -n $resource_sampler ]]; then
    kill "$resource_sampler"
    wait "$resource_sampler"
    resource_sampler=
  fi
  if (( status != 0 )); then
    echo "[energy-test] Workload failed during pair $1 ($side_label), exit $status (log: $LEG_DIR/workload.log)" >&2
    tail -n 30 "$LEG_DIR/workload.log" >&2 || true
    return "$status"
  fi
  if (( cooldown > 0 )); then
    log_step "Pair $1 ($side_label): cooling down for ${cooldown}s before idle check..."
    sleep "$cooldown"
    cpu "$LEG_DIR/cpu-idle-before.tsv"
  fi
  seconds=${ENERGY_IDLE_SECONDS:-$(python3 -c 'import json, sys; print(max(1, round(json.load(open(sys.argv[1]))["seconds"])))' "$LEG_DIR/workload.json")}
  log_step "Pair $1 ($side_label): measuring ${seconds}s idle baseline..."
  measure idle "sleep $seconds" > /dev/null 2>&1
  cpu "$LEG_DIR/cpu-idle-after.tsv"
  temp_idle_after=$(pkg_temp_c)
  printf '{"pkg_temp_before_c": %s, "pkg_temp_after_c": %s, "pkg_temp_idle_after_c": %s, "cooldown_seconds": %s, "governor": "%s", "turbo_disabled": %s}\n' \
    "$temp_before" "$temp_after" "$temp_idle_after" "$cooldown" "$(host_governor)" "$(host_turbo_disabled)" > "$LEG_DIR/host-telemetry.json"
  log_step "Pair $1 ($side_label): stopping stack..."
  run_logged "stopping stack ($side_label)" "$LEG_DIR/down.log" run "$ENERGY_DOWN"
  trap - EXIT
}

GITHUB_WORKSPACE_DIR=${GITHUB_WORKSPACE:-$PWD}
log_step "Config: project=${ENERGY_PROJECT} pairs=${pairs} meter=${meter} idle=${ENERGY_IDLE_SECONDS:-auto}s cooldown=${cooldown}s"
{
  printf 'meter=%s\npairs=%s\nproject=%s\nidle_seconds=%s\ncooldown_seconds=%s\nsample_resources=%s\nutc_start=%s\n' \
    "$meter" "$pairs" "$ENERGY_PROJECT" "${ENERGY_IDLE_SECONDS:-workload}" "$cooldown" "$sample_resources" "$(date -u +%FT%TZ)"
  [[ -z $baseline_rev ]] || printf 'baseline_revision=%s\n' "$baseline_rev"
  [[ -z $candidate_rev ]] || printf 'candidate_revision=%s\n' "$candidate_rev"
  printf 'kernel=%s\ngovernor=%s\nturbo_disabled=%s\n' "$(uname -r)" "$(host_governor)" "$(host_turbo_disabled)"
  [[ -z $perf ]] || printf 'perf=%s %s\n' "$perf" "$("$perf" --version)"
  sha256sum "$here"/run.sh "$here"/report.py "$here"/resources.py
} > "$evidence/identity.txt"
group_start "Building baseline & modified environments"
for side in baseline candidate; do
  side_label="baseline version"
  [[ $side == baseline ]] || side_label="modified (candidate) version"
  mkdir -p "$evidence/setup-$side"
  log_step "Preparing setup for $side_label..."
  run_logged "setup for $side_label" "$evidence/setup-$side/setup.log" env SIDE="$side" LEG_DIR="$evidence/setup-$side" bash -Eeuo pipefail -c "cd $(printf '%q' "$GITHUB_WORKSPACE_DIR") && $ENERGY_SETUP"
done
group_end
# Pair numbers continue across dispatches so single-pair runs still alternate order.
for pair in $(seq "$first" $((first + pairs - 1))); do
  # Alternate order so warm caches or host drift do not favour one side.
  if (( pair % 2 )); then order=(baseline candidate); else order=(candidate baseline); fi
  log_step "Starting measurement pair $pair (order: ${order[*]})"
  for side in "${order[@]}"; do leg "$pair" "$side"; done
done
log_step "Writing aggregated comparison report to $evidence/report.json"
python3 "$here/report.py" "$evidence" ${ENERGY_THRESHOLD:+--threshold "$ENERGY_THRESHOLD"} > "$evidence/report.json"
