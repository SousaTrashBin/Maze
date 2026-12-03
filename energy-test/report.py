"""Compare paired energy-test legs: energy, idle-subtracted energy and per-service CPU."""

import argparse
import json
import math
import statistics
from decimal import Decimal
from pathlib import Path

SIDES = ("baseline", "candidate")


def percent(first, second):
    return None if first is None or second is None or first <= 0 else 100 * (second / first - 1)


def cpu(path):
    samples = {}
    for line in path.read_text().splitlines():
        service, container, micros = line.split("\t")
        if service in samples:
            raise ValueError(f"Duplicate container for {service}")
        samples[service] = (container, int(micros))
    return samples


def delta(before, after):
    if before.keys() != after.keys() or not before:
        raise ValueError("CPU snapshots have different container inventories")
    result = {}
    for service, (container, start) in before.items():
        end_container, end = after[service]
        if end_container != container or end < start:
            raise ValueError(f"Container restarted or counter reset for {service}")
        result[service] = (end - start) / 1_000_000
    return result


def counts(path, services):
    """Per-service perf instructions/cycles over the workload, or None when perf was not enabled."""
    if not path.exists():
        return None
    names = dict(line.split("\t") for line in Path(f"{path}.services").read_text().splitlines())
    if sorted(names.values()) != sorted(services):
        raise ValueError("perf counted different containers than the CPU snapshots")
    result = {service: {} for service in services}
    for line in path.read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        value, _, event, group, _, enabled, *_ = line.split("\t")
        if (
            group not in names
            or event not in ("instructions", "cycles")
            or event in result[names[group]]
        ):
            raise ValueError(f"Unexpected perf line: {line!r}")
        # A container with no activity is valid. Other missing or multiplexed counts invalidate the leg.
        if value == "<not counted>":
            value = "0"
        elif not value.isdigit() or float(enabled) != 100:
            raise ValueError(f"perf did not count {event} for {names[group]} over the whole window")
        result[names[group]][event] = int(value)
    if any(len(events) != 2 for events in result.values()):
        raise ValueError("perf is missing instructions or cycles for a container")
    return result


def window(path):
    """Return (seconds, exit code) from the runner's stopwatch record."""
    raw = json.loads(path.read_text())
    if not math.isfinite(raw["seconds"]) or raw["seconds"] <= 0:
        raise ValueError(f"Invalid duration in {path.name}")
    return raw["seconds"], raw["exit_code"]


def meter(path, seconds, samples_path=None):
    """Validated CPU package joules for one window, from RAPL or historical Windows EMI evidence."""
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if raw.get("backend") == "linux-rapl":
        return rapl(raw, seconds, samples_path)
    return emi(raw, seconds)


def rapl_samples(path, zones, max_uj):
    """Integrate 1 Hz RAPL samples across multiple wraps and compute per-interval watts."""
    limits = dict(zip(zones, max_uj))
    by_zone = {zone: [] for zone in zones}
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        offset_s, zone, energy_uj = line.split("\t")
        if zone not in limits:
            raise ValueError(f"Unexpected RAPL zone in samples: {zone!r}")
        by_zone[zone].append((float(offset_s), int(energy_uj)))
    if any(len(rows) < 2 for rows in by_zone.values()):
        raise ValueError("RAPL sample file needs at least two samples per zone")
    counts_per_zone = {len(rows) for rows in by_zone.values()}
    if len(counts_per_zone) != 1:
        raise ValueError("RAPL sample file has mismatched sample counts across zones")
    zone_uj = {}
    step_count = next(iter(counts_per_zone)) - 1
    step_uj = [0] * step_count
    step_dt = None
    for zone, rows in by_zone.items():
        limit = limits[zone]
        total = 0
        dts = []
        for idx, ((t0, u0), (t1, u1)) in enumerate(zip(rows, rows[1:])):
            if u0 < 0 or u1 < 0 or t1 < t0:
                raise ValueError(f"Invalid RAPL sample ordering or counter for {zone}")
            delta_uj = (u1 - u0) % limit
            total += delta_uj
            step_uj[idx] += delta_uj
            dts.append(t1 - t0)
        zone_uj[zone] = total
        if step_dt is None:
            step_dt = dts
    watts = [uj / 1_000_000 / dt for uj, dt in zip(step_uj, step_dt) if dt >= 0.25]
    return zone_uj, watts


def rapl(raw, seconds, samples_path=None):
    """Linux powercap package counters, plus DRAM subzones when present, summed."""
    if raw["scope"] not in ("cpu-package", "cpu-package+dram") or not isinstance(
        raw["device"], str
    ):
        raise ValueError("Expected Linux RAPL CPU package (and DRAM) zones")
    counters = (raw["before_uj"], raw["after_uj"], raw["max_uj"])
    if (
        len({len(c) for c in counters}) != 1
        or not raw["before_uj"]
        or any(type(v) is not int or v < 0 for c in counters for v in c)
        or any(m <= 0 for m in raw["max_uj"])
    ):
        raise ValueError("RAPL counters must be one unsigned integer per package zone")
    zones = raw.get("zones")
    if zones is not None and (
        not isinstance(zones, list)
        or len(zones) != len(raw["before_uj"])
        or len(set(zones)) != len(zones)
        or any(not isinstance(z, str) for z in zones)
    ):
        raise ValueError("RAPL zone names must match counters uniquely")
    watts = None
    if samples_path is not None and samples_path.exists() and zones is not None:
        zone_uj, watts = rapl_samples(samples_path, zones, raw["max_uj"])
        energy = sum(zone_uj.values())
    else:
        # Fallback when 1 Hz samples are absent: assumes at most one counter wrap per zone (~262 kJ).
        per_zone = [(after - before) % limit for before, after, limit in zip(*counters)]
        zone_uj = dict(zip(zones, per_zone)) if zones is not None else None
        energy = sum(per_zone)
    counted = raw["elapsed_seconds"]
    if (
        energy <= 0
        or not math.isfinite(counted)
        or counted <= 0
        or not -0.5 <= seconds - counted <= 2
    ):
        raise ValueError("RAPL energy or interval does not cover the measured window")
    package_joules = dram_joules = None
    if zone_uj is not None:
        package_joules = (
            sum(uj for name, uj in zone_uj.items() if not name.endswith(":dram")) / 1_000_000
        )
        dram_zones = [uj for name, uj in zone_uj.items() if name.endswith(":dram")]
        dram_joules = sum(dram_zones) / 1_000_000 if dram_zones else None
    # The scope is part of the device, so legs measured with and without DRAM never pair.
    return {
        "device": f"{raw['device']}:{raw['scope']}",
        "joules": energy / 1_000_000,
        "seconds": counted,
        "package_joules": package_joules,
        "dram_joules": dram_joules,
        "power_watts_median": statistics.median(watts) if watts else None,
        "power_watts_max": max(watts) if watts else None,
        "power_watts_stdev": statistics.stdev(watts) if watts and len(watts) >= 2 else None,
    }


def emi(raw, seconds):
    """Validated Windows EMI CPU package joules for one window.

    Collection was removed with the WSL runner; this parser keeps the 2026-11 WSL evidence readable."""
    if (raw["backend"], raw["scope"], raw["channel"]) != (
        "windows-emi",
        "cpu-package",
        "RAPL_Package0_PKG",
    ):
        raise ValueError("Expected the CPU package EMI channel")
    for name in ("before_pwh", "after_pwh", "before_ticks", "after_ticks"):
        if type(raw[name]) is not int or raw[name] < 0:
            raise ValueError("EMI counters must be unsigned integers")
    energy = Decimal(raw["after_pwh"]) - Decimal(raw["before_pwh"])
    counted = (raw["after_ticks"] - raw["before_ticks"]) / 10_000_000
    if energy <= 0 or counted <= 0:
        raise ValueError("EMI energy and time counters must increase")
    # The stopwatch includes PowerShell and WSL startup before the EMI counter starts.
    if not -0.5 <= seconds - counted <= 30 or abs(counted - raw["elapsed_seconds"]) > 0.5:
        raise ValueError("EMI interval differs from the measured window")
    return {
        "device": raw["device"],
        "joules": float(energy * Decimal("0.0000000036")),
        "seconds": counted,
    }


def leg(path):
    seconds, status = window(path / "workload.json")
    idle_seconds, idle_status = window(path / "idle.json")
    if status != 0 or idle_status != 0:
        raise ValueError(f"{path}: workload or idle window failed")
    start = cpu(path / "cpu-workload-before.tsv")
    middle = cpu(path / "cpu-workload-after.tsv")
    idle_start = (
        cpu(path / "cpu-idle-before.tsv") if (path / "cpu-idle-before.tsv").exists() else middle
    )
    load = delta(start, middle)
    idle = delta(idle_start, cpu(path / "cpu-idle-after.tsv"))
    # CPU each service would have used anyway over the workload's duration (heartbeats, schedulers).
    dynamic = {service: load[service] - idle[service] * seconds / idle_seconds for service in load}
    result = {
        "seconds": seconds,
        "service_cpu_seconds": load,
        "service_dynamic_cpu_seconds": dynamic,
        "cpu_seconds": sum(load.values()),
        "dynamic_cpu_seconds": sum(dynamic.values()),
        "device": None,
        "joules": None,
        "idle_watts": None,
        "dynamic_joules": None,
        "package_joules": None,
        "dram_joules": None,
        "dynamic_package_joules": None,
        "dynamic_dram_joules": None,
        "power_watts_median": None,
        "power_watts_max": None,
        "idle_watts_stdev": None,
        "service_dynamic_joules": None,
        "service_dynamic_joules_by_cycles": None,
        "service_instructions": None,
        "instructions": None,
        "service_cycles": None,
        "cycles": None,
        "host_telemetry": None,
    }
    telemetry = path / "host-telemetry.json"
    if telemetry.exists():
        result["host_telemetry"] = json.loads(telemetry.read_text())
    hardware = counts(path / "perf-workload.tsv", load)
    if hardware is not None:
        result.update(
            service_instructions={
                service: value["instructions"] for service, value in hardware.items()
            },
            instructions=sum(value["instructions"] for value in hardware.values()),
            service_cycles={service: value["cycles"] for service, value in hardware.items()},
            cycles=sum(value["cycles"] for value in hardware.values()),
        )
    if (path / "workload-meter.json").exists():
        work = meter(path / "workload-meter.json", seconds, path / "workload-rapl-samples.tsv")
        rest = meter(path / "idle-meter.json", idle_seconds, path / "idle-rapl-samples.tsv")
        if work["device"] != rest["device"]:
            raise ValueError("Workload and idle windows used different meters")
        idle_watts = rest["joules"] / rest["seconds"]
        dynamic_joules = work["joules"] - idle_watts * work["seconds"]
        positive = {service: max(value, 0) for service, value in dynamic.items()}
        total = sum(positive.values())
        result.update(
            device=work["device"],
            joules=work["joules"],
            idle_watts=idle_watts,
            dynamic_joules=dynamic_joules,
            package_joules=work.get("package_joules"),
            dram_joules=work.get("dram_joules"),
            power_watts_median=work.get("power_watts_median"),
            power_watts_max=work.get("power_watts_max"),
            idle_watts_stdev=rest.get("power_watts_stdev"),
        )
        if work.get("package_joules") is not None and rest.get("package_joules") is not None:
            result["dynamic_package_joules"] = (
                work["package_joules"]
                - (rest["package_joules"] / rest["seconds"]) * work["seconds"]
            )
        if work.get("dram_joules") is not None and rest.get("dram_joules") is not None:
            result["dynamic_dram_joules"] = (
                work["dram_joules"] - (rest["dram_joules"] / rest["seconds"]) * work["seconds"]
            )
        if dynamic_joules > 0 and total > 0:
            result["service_dynamic_joules"] = {
                service: dynamic_joules * value / total for service, value in positive.items()
            }
        if dynamic_joules > 0 and result["cycles"]:
            result["service_dynamic_joules_by_cycles"] = {
                service: dynamic_joules * value / result["cycles"]
                for service, value in result["service_cycles"].items()
            }
    return result


MIN_CPU_SECONDS = 0.5
MIN_CPU_SHARE = 0.01
METRICS = (
    "seconds",
    "joules",
    "dynamic_joules",
    "cpu_seconds",
    "dynamic_cpu_seconds",
    "instructions",
    "cycles",
)
# A shift in warm idle power suggests other activity on the measured host.
MAX_IDLE_POWER_DIFFERENCE = 0.10


def compare(baseline, candidate):
    if baseline["service_cpu_seconds"].keys() != candidate["service_cpu_seconds"].keys():
        raise ValueError("Paired legs ran different services")
    if (baseline["instructions"] is None) != (candidate["instructions"] is None):
        raise ValueError("Only one leg has perf counts")
    if baseline["device"] != candidate["device"]:
        raise ValueError("Paired legs used different meters")
    change = {name: percent(baseline[name], candidate[name]) for name in METRICS}
    first, second = baseline["idle_watts"], candidate["idle_watts"]
    inconclusive = None
    if (
        first is not None
        and second is not None
        and (abs(first - second) > MAX_IDLE_POWER_DIFFERENCE * min(first, second))
    ):
        inconclusive = (
            f"Idle power differs between legs ({first:.1f} W vs {second:.1f} W): other host activity "
            "likely, so energy changes are withheld. CPU changes count only the app's containers."
        )
        change["joules"] = change["dynamic_joules"] = None
    return {
        "change_percent": change,
        "energy_inconclusive": inconclusive,
        "service_cpu_change_percent": {
            service: percent(value, candidate["service_cpu_seconds"][service])
            for service, value in baseline["service_cpu_seconds"].items()
        },
        "service_dynamic_cpu_change_percent": {
            service: percent(value, candidate["service_dynamic_cpu_seconds"][service])
            for service, value in baseline["service_dynamic_cpu_seconds"].items()
        },
        "service_instructions_change_percent": None
        if baseline["instructions"] is None
        else {
            service: percent(value, candidate["service_instructions"][service])
            for service, value in baseline["service_instructions"].items()
        },
        "service_cycles_change_percent": None
        if baseline["cycles"] is None
        else {
            service: percent(value, candidate["service_cycles"][service])
            for service, value in baseline["service_cycles"].items()
        },
    }


def median(values):
    values = [value for value in values if value is not None]
    return statistics.median(values) if values else None


def read_revisions(evidence):
    path = evidence / "identity.txt"
    if not path.is_file():
        return None
    revs = {}
    for line in path.read_text().splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key == "baseline_revision" and value:
            revs["baseline"] = value
        elif key == "candidate_revision" and value:
            revs["candidate"] = value
    return revs or None


def report(evidence, threshold):
    pairs = sorted(evidence.glob("pair-*"), key=lambda path: int(path.name.removeprefix("pair-")))
    if not pairs:
        raise ValueError("No pairs found")
    results = []
    for path in pairs:
        legs = {side: leg(path / side) for side in SIDES}
        results.append({"pair": path.name, **legs, **compare(legs["baseline"], legs["candidate"])})
    services = sorted(
        results[0]["service_cpu_change_percent"],
        key=lambda service: -results[0]["baseline"]["service_cpu_seconds"][service],
    )
    summary = {name: median(entry["change_percent"][name] for entry in results) for name in METRICS}
    # Percent changes of near-idle services are noise; only flag services doing measurable work.
    total = median(entry["baseline"]["cpu_seconds"] for entry in results)
    busy = {
        service
        for service in services
        if median(entry["baseline"]["service_cpu_seconds"][service] for entry in results)
        >= max(MIN_CPU_SECONDS, MIN_CPU_SHARE * total)
    }
    by_service = {
        service: median(entry["service_cpu_change_percent"][service] for entry in results)
        for service in services
    }
    dynamic_by_service = {
        service: median(entry["service_dynamic_cpu_change_percent"][service] for entry in results)
        for service in services
    }
    instructions = None
    if all(entry["service_instructions_change_percent"] is not None for entry in results):
        instructions = {
            service: median(
                entry["service_instructions_change_percent"][service] for entry in results
            )
            for service in services
        }
    cycles = None
    if all(entry["service_cycles_change_percent"] is not None for entry in results):
        cycles = {
            service: median(entry["service_cycles_change_percent"][service] for entry in results)
            for service in services
        }
    revisions = read_revisions(evidence)
    out = {
        "threshold_percent": threshold,
        "pairs": results,
        "energy_inconclusive_pairs": [
            entry["pair"] for entry in results if entry["energy_inconclusive"]
        ],
        "median_change_percent": summary,
        "median_service_cpu_change_percent": by_service,
        "median_service_dynamic_cpu_change_percent": dynamic_by_service,
        "median_service_instructions_change_percent": instructions,
        "median_service_cycles_change_percent": cycles,
        # Report-only: a single pair shows direction; repeated pairs are needed before gating merges.
        "exceeds_threshold": {
            name: value is not None and value > threshold for name, value in summary.items()
        },
        "services_exceeding_threshold": [
            service
            for service, value in by_service.items()
            if service in busy and value is not None and value > threshold
        ],
        "min_flag_cpu_seconds": max(MIN_CPU_SECONDS, MIN_CPU_SHARE * total),
    }
    if revisions is not None:
        out["revisions"] = revisions
    return out


_METRIC_ROWS = (
    ("dynamic_cpu_seconds", "Active CPU (above idle)", "cpu_s"),
    ("cpu_seconds", "Total container CPU", "cpu_s"),
    ("dynamic_joules", "Active metered energy (above idle)", "joules"),
    ("joules", "Total metered energy", "joules"),
    ("instructions", "CPU instructions executed", "count"),
    ("cycles", "CPU clock cycles", "count"),
    ("seconds", "Workload run duration", "seconds"),
)


def _format_metric_value(kind, value):
    if value is None:
        return "n/a"
    if kind == "cpu_s":
        return f"{value:.2f} s"
    if kind == "seconds":
        return f"{value:.1f} s"
    if kind == "joules":
        return f"{value:.1f} J" if abs(value) < 100 else f"{value:.0f} J"
    if kind == "count":
        if abs(value) >= 1e9:
            return f"{value / 1e9:.2f}B"
        if abs(value) >= 1e6:
            return f"{value / 1e6:.2f}M"
        if abs(value) >= 1e3:
            return f"{value / 1e3:.1f}k"
        return f"{value:.0f}"
    return f"{value:.2f}"


def markdown(result):
    def pct_cell(value):
        return "n/a" if value is None else f"{value:+.1f}%"

    pairs = result["pairs"]
    threshold = result.get("threshold_percent", 5.0)
    flagged = result.get("services_exceeding_threshold") or []
    med_change = result["median_change_percent"]
    inconclusive = set(result.get("energy_inconclusive_pairs") or [])
    threshold_label = f"{threshold:+g}%"
    pair_label = "pair" if len(pairs) == 1 else "pairs"
    lines = [f"### CPU and energy benchmark ({len(pairs)} {pair_label})", ""]

    measured = [
        f"{label} changed {pct_cell(med_change[key])}"
        for key, label in (
            ("dynamic_cpu_seconds", "Active CPU"),
            ("cpu_seconds", "Total container CPU"),
            ("dynamic_joules", "Active metered energy"),
        )
        if med_change.get(key) is not None
    ]
    if measured:
        lines += [". ".join(measured) + ".", ""]
    if flagged:
        services = ", ".join(f"`{service}`" for service in flagged)
        lines += [f"Total CPU rose more than {threshold_label} for {services}.", ""]

    lines += [
        "| Metric | Baseline median | Modified median | Median paired change |",
        "|---|---:|---:|---:|",
    ]
    energy_metrics = {"joules", "dynamic_joules"}
    for key, label, unit_kind in _METRIC_ROWS:
        comparable = (
            [entry for entry in pairs if entry["pair"] not in inconclusive]
            if key in energy_metrics
            else pairs
        )
        base_med = median(entry["baseline"].get(key) for entry in comparable)
        cand_med = median(entry["candidate"].get(key) for entry in comparable)
        pct = med_change.get(key)
        if base_med is None and cand_med is None and pct is None:
            continue
        lines.append(
            f"| {label} | {_format_metric_value(unit_kind, base_med)} | "
            f"{_format_metric_value(unit_kind, cand_med)} | {pct_cell(pct)} |"
        )

    if inconclusive:
        labels = ", ".join(sorted(inconclusive))
        lines += ["", f"Energy withheld for {labels} because idle power differed between versions."]
    elif all(entry["baseline"].get("joules") is None for entry in pairs):
        lines += ["", "This run recorded CPU time without a hardware energy reading."]
    if any(entry["baseline"].get("joules") is not None for entry in pairs):
        lines += [
            "",
            "Metered energy covers the CPU package and any DRAM counters the meter includes.",
        ]

    instructions = result["median_service_instructions_change_percent"] or {}
    cycles = result.get("median_service_cycles_change_percent") or {}
    dyn_service = result.get("median_service_dynamic_cpu_change_percent") or {}
    min_cpu = result.get("min_flag_cpu_seconds") or 0.0
    show_perf = any(value is not None for value in (*instructions.values(), *cycles.values()))

    headers = ["Service", "Total CPU change", "Active CPU change"]
    if show_perf:
        headers.extend(["Instructions Change", "Cycles Change"])
    headers.append("Total CPU threshold")
    lines += ["", "| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    for service, total_pct in result["median_service_cpu_change_percent"].items():
        base_svc_cpu = median(
            entry["baseline"]["service_cpu_seconds"].get(service) for entry in pairs
        )
        if service in flagged:
            status = f"Above {threshold_label}"
        elif base_svc_cpu is not None and base_svc_cpu < min_cpu:
            status = "Low baseline CPU"
        elif total_pct is None:
            status = "Change unavailable"
        else:
            status = f"At or below {threshold_label}"
        row_cells = [service, pct_cell(total_pct), pct_cell(dyn_service.get(service))]
        if show_perf:
            row_cells.extend([pct_cell(instructions.get(service)), pct_cell(cycles.get(service))])
        row_cells.append(status)
        lines.append("| " + " | ".join(row_cells) + " |")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--threshold", type=float, default=5.0)
    parser.add_argument("--markdown", action="store_true")
    args = parser.parse_args()
    result = report(args.evidence, args.threshold)
    print(markdown(result) if args.markdown else json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
