"""Qualify an energy-test campaign from several runs' report.json files.

Unchanged pairs (candidate = baseline) give each metric's and each service's noise; control
pairs (a known added cost) must rise above it. A metric qualifies when at least `share` of the
unchanged pairs stay within +/-threshold and at least `share` of the control pairs rise by more
than threshold. Missing or withheld values count against qualification.
"""

import argparse
import json
import math
import random
import statistics
from pathlib import Path

# Judged metrics, fixed before the campaign (paper Section 5.8); total energy is context only.
JUDGED = ("cpu_seconds", "dynamic_joules")
CONTEXT = ("joules", "instructions", "cycles")


def window_cpu(leg):
    """Total container CPU seconds after each 10 s sample of cpu-samples.tsv, or {} without samples."""
    path = leg / "cpu-samples.tsv"
    if not path.exists():
        return {}
    samples = {}
    for line in path.read_text().splitlines():
        offset, service, usage = line.split("\t")
        samples.setdefault(int(offset), {})[service] = int(usage)
    start = samples.get(0, {})
    # A sample missing a service (a slow read at the window edge) is skipped rather than guessed.
    return {
        offset: sum(usage[s] - start[s] for s in start) / 1e6
        for offset, usage in samples.items()
        if offset and start and usage.keys() == start.keys()
    }


def window_energy(leg, idle_watts):
    """Dynamic joules over the first 10, 20, ... seconds from workload-rapl-samples.tsv, or {}."""
    samples_path = leg / "workload-rapl-samples.tsv"
    meter_path = leg / "workload-meter.json"
    if idle_watts is None or not samples_path.exists() or not meter_path.exists():
        return {}
    raw = json.loads(meter_path.read_text(encoding="utf-8-sig"))
    zones = raw.get("zones")
    if raw.get("backend") != "linux-rapl" or not zones:
        return {}
    limits = dict(zip(zones, raw["max_uj"]))
    by_zone = {zone: [] for zone in zones}
    for line in samples_path.read_text().splitlines():
        if not line.strip():
            continue
        offset_s, zone, energy_uj = line.split("\t")
        if zone in by_zone:
            by_zone[zone].append((float(offset_s), int(energy_uj)))
    if (
        any(len(rows) < 2 for rows in by_zone.values())
        or len({len(rows) for rows in by_zone.values()}) != 1
    ):
        return {}
    count = len(next(iter(by_zone.values())))
    times = [row[0] for row in next(iter(by_zone.values()))]
    cumulative = [0.0] * count
    for zone, rows in by_zone.items():
        limit = limits[zone]
        total = 0
        for idx in range(1, count):
            total += (rows[idx][1] - rows[idx - 1][1]) % limit
            cumulative[idx] += total / 1_000_000
    windows = {}
    max_offset = int(times[-1] // 10) * 10
    for offset in range(10, max_offset + 1, 10):
        idx = min(range(1, count), key=lambda i: abs(times[i] - offset))
        if abs(times[idx] - offset) <= 0.6:
            windows[offset] = cumulative[idx] - idle_watts * times[idx]
    return windows


def greater(quiet, rising):
    """One-sided Mann-Whitney p-value that rising changes exceed quiet ones (normal approximation, ties averaged)."""
    x, y = [v for v in quiet if v is not None], [v for v in rising if v is not None]
    if len(x) < 3 or len(y) < 3:
        return None
    values = sorted((v, side) for side, group in ((0, x), (1, y)) for v in group)
    ranks, i, ties = {}, 0, 0
    while i < len(values):
        j = i
        while j < len(values) and values[j][0] == values[i][0]:
            j += 1
        ranks[values[i][0]] = (i + j + 1) / 2
        ties += (j - i) ** 3 - (j - i)
        i = j
    n, m = len(x), len(y)
    u = sum(ranks[v] for v in y) - m * (m + 1) / 2
    variance = n * m / 12 * (n + m + 1 - ties / ((n + m) * (n + m - 1)))
    if variance <= 0:
        return None
    return 0.5 * math.erfc((u - n * m / 2 - 0.5) / math.sqrt(variance) / math.sqrt(2))


def holm(p_values):
    """Holm-adjusted p-values for many services tested at once (None stays None)."""
    known = sorted((p, name) for name, p in p_values.items() if p is not None)
    adjusted, running = dict.fromkeys(p_values), 0
    for index, (p, name) in enumerate(known):
        running = max(running, min(1, (len(known) - index) * p))
        adjusted[name] = running
    return adjusted


def interval(values, resamples=10_000, seed=0):
    """Seeded bootstrap 95% interval of the median."""
    values = [v for v in values if v is not None]
    if len(values) < 3:
        return None
    rng = random.Random(seed)
    medians = sorted(
        statistics.median(rng.choices(values, k=len(values))) for _ in range(resamples)
    )
    return [medians[int(0.025 * resamples)], medians[int(0.975 * resamples) - 1]]


def pairs(paths):
    found = []
    for path in paths:
        report = json.loads((Path(path) / "report.json").read_text())
        for pair in report["pairs"]:
            base, cand = (
                window_cpu(Path(path) / pair["pair"] / side) for side in ("baseline", "candidate")
            )
            windows = {
                offset: 100 * (cand[offset] / base[offset] - 1)
                for offset in base.keys() & cand.keys()
                if base[offset] > 0
            }
            energy_windows = {}
            if not pair.get("energy_inconclusive"):
                base_e = window_energy(
                    Path(path) / pair["pair"] / "baseline",
                    (pair.get("baseline") or {}).get("idle_watts"),
                )
                cand_e = window_energy(
                    Path(path) / pair["pair"] / "candidate",
                    (pair.get("candidate") or {}).get("idle_watts"),
                )
                energy_windows = {
                    offset: 100 * (cand_e[offset] / base_e[offset] - 1)
                    for offset in base_e.keys() & cand_e.keys()
                    if base_e[offset] > 0
                }
            found.append(
                {
                    "run": str(path),
                    "window_cpu_change_percent": windows,
                    "window_energy_change_percent": energy_windows,
                    **pair,
                }
            )
    return found


def metric(entries, name):
    return [entry["change_percent"].get(name) for entry in entries]


def campaign(unchanged, control, threshold=5.0, share=0.9, minimum=10, alpha=0.05):
    if len(unchanged) < minimum or len(control) < minimum:
        reason = f"needs at least {minimum} unchanged and {minimum} control pairs"
    else:
        reason = None
    metrics = {}
    for name in (*JUDGED, *CONTEXT):
        quiet, rising = metric(unchanged, name), metric(control, name)
        within = sum(v is not None and abs(v) <= threshold for v in quiet)
        above = sum(v is not None and v > threshold for v in rising)
        values = [v for v in quiet if v is not None], [v for v in rising if v is not None]
        metrics[name] = {
            "judged": name in JUDGED,
            "unchanged_within": f"{within}/{len(quiet)}",
            "control_above": f"{above}/{len(rising)}",
            "unchanged_median": statistics.median(values[0]) if values[0] else None,
            "control_median": statistics.median(values[1]) if values[1] else None,
            "control_median_interval": interval(rising),
            "p_control_greater": greater(quiet, rising),
            "qualified": reason is None
            and within >= share * len(quiet)
            and above >= share * len(rising),
        }
    services = sorted(
        {s for entry in (*unchanged, *control) for s in entry["service_cpu_change_percent"]}
    )
    per_service = {}
    for service in services:
        per_service[service] = {}
        for key, label in (
            ("service_cpu_change_percent", "cpu"),
            ("service_instructions_change_percent", "instructions"),
            ("service_cycles_change_percent", "cycles"),
        ):
            quiet = [(e.get(key) or {}).get(service) for e in unchanged]
            rising = [(e.get(key) or {}).get(service) for e in control]
            known = [abs(v) for v in quiet if v is not None]
            if label != "cpu" and not known:
                continue
            # A service's noise band is the largest change seen without any code change.
            band = max(known) if known else None
            median = (
                statistics.median([v for v in rising if v is not None])
                if any(v is not None for v in rising)
                else None
            )
            stats = {
                "noise_band": band,
                "control_median": median,
                "control_median_interval": interval(rising),
                "p_control_greater": greater(quiet, rising),
                "flagged": band is not None
                and median is not None
                and median > max(band, threshold),
            }
            if label == "cpu":
                per_service[service].update(stats)
            else:
                per_service[service][label] = stats
    # Many services are tested at once: a flag also needs a Holm-adjusted p-value below alpha.
    for label in ("cpu", "instructions", "cycles"):
        rows = {s: (v if label == "cpu" else v.get(label)) for s, v in per_service.items()}
        adjusted = holm({s: row["p_control_greater"] for s, row in rows.items() if row})
        for service, row in rows.items():
            if row:
                row["p_adjusted"] = adjusted[service]
                row["significant"] = (
                    row["flagged"] and adjusted[service] is not None and adjusted[service] < alpha
                )

    def score_windows(key):
        offsets = sorted({o for e in (*unchanged, *control) for o in e.get(key, {})})
        result = {}
        for offset in offsets:
            quiet = [e.get(key, {}).get(offset) for e in unchanged]
            rising = [e.get(key, {}).get(offset) for e in control]
            within = sum(v is not None and abs(v) <= threshold for v in quiet)
            above = sum(v is not None and v > threshold for v in rising)
            result[str(offset)] = {
                "unchanged_within": f"{within}/{len(quiet)}",
                "control_above": f"{above}/{len(rising)}",
                "qualified": reason is None
                and within >= share * len(quiet)
                and above >= share * len(rising),
            }
        return result

    return {
        "threshold_percent": threshold,
        "required_share": share,
        "pairs": {"unchanged": len(unchanged), "control": len(control)},
        "insufficient": reason,
        "metrics": metrics,
        "qualified": all(m["qualified"] for name, m in metrics.items() if name in JUDGED),
        "services": per_service,
        "flagged_services": [s for s, v in per_service.items() if v["flagged"]],
        "significant_services": [s for s, v in per_service.items() if v.get("significant")],
        "significant_instruction_services": [
            s for s, v in per_service.items() if v.get("instructions", {}).get("significant")
        ],
        "significant_cycle_services": [
            s for s, v in per_service.items() if v.get("cycles", {}).get("significant")
        ],
        "cpu_windows": score_windows("window_cpu_change_percent"),
        "energy_windows": score_windows("window_energy_change_percent"),
        "energy_withheld": [
            f"{e.get('run', 'run')}:{e['pair']}"
            for e in (*unchanged, *control)
            if e.get("energy_inconclusive")
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--unchanged", nargs="+", required=True, help="Run directories of unchanged pairs"
    )
    parser.add_argument(
        "--control", nargs="+", required=True, help="Run directories of control pairs"
    )
    parser.add_argument("--threshold", type=float, default=5.0)
    args = parser.parse_args()
    result = campaign(pairs(args.unchanged), pairs(args.control), args.threshold)
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0 if result["qualified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
