"""Fit per-unit CPU and energy costs of MAZE's static work counts and emit calibration-profile.json.

Supports two calibration modes over energy-test evidence:
1. Snapshot mode (`--profiles`, `--mix`, `--runs`): fits unit costs from a single revision's
   performance tests (MAZE OperationProfile export + measured baseline legs), supporting multiple
   independently varied (`--mix`, `--runs`) workload cases so unit costs remain identifiable.
2. Delta mode (`--pair`, `--mix`, `--control`, `--unchanged`): fits unit costs from paired
   known-change deltas (legacy benchmark mode).

Both modes check column identifiability, reject empty/all-zero fits, derive noise bands strictly
from paired idle-subtracted dynamic CPU percentages, record strict provenance, optionally validate
on a held-out revision pair (`--held-out-pair`, `--held-out-runs`), and run week-over-week drift
and compatibility checks (`--previous-profile`, `--diff-report`, `--diff-runs`).
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import math
import re
import statistics
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

FEATURES = ("requests", "data_accesses", "statements", "database")
_TERM = re.compile(r"([+-])(\d*)(n(?:\^(\d+))?)?")
_VARIABLE = re.compile(r"^\{[^}]*\}$|^\$\{[^}]*\}$|^\*$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
DEFAULT_MAX_AGE_DAYS = 14
DEFAULT_DRIFT_TOLERANCE_PERCENT = 15.0


def polynomial(text: str, n: float) -> float:
    """Value of MAZE's signed polynomial rendering ("+60 +65n", "-2n^2") at n."""
    total = 0.0
    for sign, magnitude, variable, power in _TERM.findall(text.replace(" ", "")):
        coefficient = int(magnitude) if magnitude else 1
        degree = (int(power) if power else 1) if variable else 0
        total += (1 if sign == "+" else -1) * coefficient * n**degree
    return total


def _segments(path: str) -> list[str]:
    return [s for s in path.split("?", 1)[0].strip("/").split("/") if s]


def route_matches(request: str, declared: str) -> bool:
    left, right = _segments(request), _segments(declared)
    return len(left) == len(right) and all(
        a == b or _VARIABLE.match(a) or _VARIABLE.match(b) for a, b in zip(left, right)
    )


def route_specificity(request: str, declared: str) -> int:
    """How loosely a matching route fits the request; lower score is more specific."""
    score = 0
    for a, b in zip(_segments(request), _segments(declared)):
        if _VARIABLE.match(a):
            score += 0 if _VARIABLE.match(b) else 2
        elif _VARIABLE.match(b):
            score += 1
    return score


def deltas(report: dict) -> list[tuple[str, str, str, str, dict[str, str]]]:
    """(entry service, entry method, entry path, service, {counter: polynomial}) per energy finding."""
    energy = next(p for p in report["reports"] if p["pillar"] == "energy")
    found = []
    for result in energy.get("results") or []:
        for violation in result.get("violations") or []:
            presentation = violation.get("presentation") or {}
            identity = presentation.get("identity") or []
            if len(identity) == 4:
                values = {e["label"]: e["value"] for e in presentation.get("entities", [])[2:]}
                found.append((*identity, values))
    return found


def resolve_mix_counts(
    mix: dict, known_entries: list[tuple[str, str, str]]
) -> tuple[dict[tuple[str, str, str], int], list[str]]:
    """Resolve each workload-mix entry to at most one canonical endpoint by specificity."""
    unique_entries = sorted(set(known_entries))
    counts: dict[tuple[str, str, str], int] = {}
    unmatched: list[str] = []
    for key, count in mix["requests"].items():
        parts = key.split(" ")
        if len(parts) == 2:
            owner_filter: str | None = None
            method, path = parts
        elif len(parts) == 3:
            owner_filter, method, path = parts
        else:
            raise ValueError(f"Invalid workload request: {key}")
        if type(count) is not int or count < 0:
            raise ValueError(f"{key}: request count must be a non-negative integer")
        matches = [
            (entry, verb, route)
            for entry, verb, route in unique_entries
            if (owner_filter is None or entry == owner_filter)
            and (verb == method or verb == "ANY")
            and route_matches(path, route)
        ]
        if not matches:
            unmatched.append(key)
            continue

        scored = [
            ((0 if verb == method else 1, route_specificity(path, route)), (entry, verb, route))
            for entry, verb, route in matches
        ]
        min_score = min(score for score, _ in scored)
        best = [candidate for score, candidate in scored if score == min_score]
        if len(best) > 1:
            raise ValueError(
                f"{key}: ambiguous route matches across entry service(s) {sorted(best)}; "
                "use SERVICE METHOD PATH"
            )
        counts[best[0]] = counts.get(best[0], 0) + count
    return counts, unmatched


def _apply_databases(per_service: dict[str, dict[str, float]], mix: dict) -> None:
    for database, users in mix.get("databases", {}).items():
        accesses = sum(
            r["data_accesses"] for s, r in per_service.items() if users == "*" or s in users
        )
        per_service[database] = dict.fromkeys(FEATURES, 0.0) | {"database": accesses}


def _energy_report_from_diff(report: dict) -> dict | None:
    for row in report.get("reports") or ():
        if isinstance(row, dict) and row.get("pillar") == "energy":
            return row
    return None


def _extract_route_inventory(
    *,
    report: dict | None = None,
    profile_doc: dict | None = None,
    profiles_doc: dict | None = None,
    explicit: list[tuple[str, str, str]] | None = None,
) -> list[tuple[str, str, str]]:
    """Collect canonical (service, method, path) tuples from profiles, profiles_doc, and/or report."""
    entries: set[tuple[str, str, str]] = set()
    if explicit:
        entries.update((str(s), str(m), str(p)) for s, m, p in explicit)
    if profiles_doc and isinstance(profiles_doc.get("profiles"), list):
        for prof in profiles_doc["profiles"]:
            if isinstance(prof, dict) and all(k in prof for k in ("service", "method", "path")):
                entries.add((str(prof["service"]), str(prof["method"]), str(prof["path"])))
    if profile_doc and isinstance(profile_doc.get("route_inventory"), list):
        for entry in profile_doc["route_inventory"]:
            if isinstance(entry, (list, tuple)) and len(entry) == 3:
                entries.add((str(entry[0]), str(entry[1]), str(entry[2])))
    if report:
        energy = _energy_report_from_diff(report)
        if energy and isinstance(energy.get("route_inventory"), list):
            for entry in energy["route_inventory"]:
                if isinstance(entry, (list, tuple)) and len(entry) == 3:
                    entries.add((str(entry[0]), str(entry[1]), str(entry[2])))
    return sorted(entries)


def _is_finite_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _pair_dynamic_cpu_change_percent(pair: dict) -> float | None:
    """Extract paired idle-subtracted dynamic CPU % change (never falls back to gross cpu_seconds)."""
    cp = pair.get("change_percent") or {}
    dyn = cp.get("dynamic_cpu_seconds")
    if _is_finite_number(dyn):
        return float(dyn)
    base = (pair.get("baseline") or {}).get("dynamic_cpu_seconds")
    cand = (pair.get("candidate") or {}).get("dynamic_cpu_seconds")
    if _is_finite_number(base) and _is_finite_number(cand) and float(base) > 0:
        return 100.0 * (float(cand) / float(base) - 1.0)
    return None


def _calibrated_services(baselines: dict) -> set[str]:
    """Collect calibrated services with a positive finite dynamic CPU baseline."""
    services = baselines.get("services")
    if not isinstance(services, dict):
        return set()
    return {
        str(name)
        for name, row in services.items()
        if isinstance(row, dict)
        and _is_finite_number(row.get("dynamic_cpu_seconds"))
        and float(row["dynamic_cpu_seconds"]) > 0
    }


def _run_revisions(run: Path, run_doc: dict) -> tuple[str | None, str | None]:
    revs = run_doc.get("revisions")
    if isinstance(revs, dict) and (revs.get("baseline") or revs.get("candidate")):
        return revs.get("baseline"), revs.get("candidate")
    identity = run / "identity.txt"
    if identity.is_file():
        parsed: dict[str, str] = {}
        for line in identity.read_text().splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                if key in ("baseline_revision", "candidate_revision") and value:
                    parsed[key] = value
        if parsed:
            return parsed.get("baseline_revision"), parsed.get("candidate_revision")
    return None, None


def _run_measured_services(run_doc: dict) -> set[str]:
    """Collect service names with finite paired per-service dynamic CPU measurements."""
    services: set[str] = set()
    for pair in run_doc.get("pairs") or ():
        dyn_svc = pair.get("service_dynamic_cpu_change_percent")
        if isinstance(dyn_svc, dict):
            for name, val in dyn_svc.items():
                if _is_finite_number(val):
                    services.add(str(name))
        base_svc = (pair.get("baseline") or {}).get("service_dynamic_cpu_seconds")
        cand_svc = (pair.get("candidate") or {}).get("service_dynamic_cpu_seconds")
        if isinstance(base_svc, dict) and isinstance(cand_svc, dict):
            for name in base_svc.keys() & cand_svc.keys():
                b_val = base_svc[name]
                c_val = cand_svc[name]
                if (
                    _is_finite_number(b_val)
                    and _is_finite_number(c_val)
                    and float(b_val) > 0
                    and float(c_val) >= 0
                ):
                    services.add(str(name))
    return services


def exercised(
    report: dict,
    mix: dict,
    n: float,
    *,
    route_inventory: list[tuple[str, str, str]] | None = None,
) -> dict[str, dict[str, float]]:
    """Per service (and database container): exercised delta per feature resolved over full route inventory."""
    per_service: dict[str, dict[str, float]] = {}
    findings = deltas(report)
    candidates = sorted(
        set([(e, v, r) for e, v, r, _, _ in findings])
        | set(_extract_route_inventory(report=report, explicit=route_inventory))
    )
    counts, _ = resolve_mix_counts(mix, candidates)
    for entry, method, path, service, values in findings:
        count = counts.get((entry, method, path), 0)
        if not count:
            continue
        row = per_service.setdefault(service, dict.fromkeys(FEATURES, 0.0))
        for label, value in values.items():
            feature = "requests" if label.startswith("requests ") else label.replace(" ", "_")
            if feature in row:
                row[feature] += count * polynomial(value, n)
    _apply_databases(per_service, mix)
    return per_service


def exercised_from_profiles(profiles_doc: dict, mix: dict, n: float) -> dict[str, dict[str, float]]:
    """Per service (and database container): exercised static work over one measured leg from MAZE profiles."""
    if profiles_doc.get("schema_version") != 1 or not isinstance(
        profiles_doc.get("profiles"), list
    ):
        raise ValueError("Expected schema_version 1 profiles document")
    profiles = profiles_doc["profiles"]
    counts, _ = resolve_mix_counts(mix, [(p["service"], p["method"], p["path"]) for p in profiles])
    per_service: dict[str, dict[str, float]] = {}
    for profile in profiles:
        entry, method, path = profile["service"], profile["method"], profile["path"]
        count = counts.get((entry, method, path), 0)
        if not count:
            continue
        for service, demand in (profile.get("demand") or {}).items():
            row = per_service.setdefault(service, dict.fromkeys(FEATURES, 0.0))
            for poly in (demand.get("requests") or {}).values():
                row["requests"] += count * polynomial(poly, n)
            if demand.get("data_accesses"):
                row["data_accesses"] += count * polynomial(demand["data_accesses"], n)
            if demand.get("statements"):
                row["statements"] += count * polynomial(demand["statements"], n)
    _apply_databases(per_service, mix)
    return per_service


def _leg_energy_by_service(leg: dict) -> tuple[dict[str, float] | None, bool]:
    if leg.get("service_dynamic_joules_by_cycles"):
        return leg["service_dynamic_joules_by_cycles"], True
    if leg.get("service_dynamic_joules"):
        return leg["service_dynamic_joules"], False
    return None, False


def measured(runs: list[Path]) -> dict[str, float]:
    """Median candidate-minus-baseline CPU seconds above idle per container, over all pairs."""
    changes: dict[str, list[float]] = {}
    for run in runs:
        for pair in json.loads((run / "report.json").read_text())["pairs"]:
            before = pair["baseline"]["service_dynamic_cpu_seconds"]
            after = pair["candidate"]["service_dynamic_cpu_seconds"]
            for service in before.keys() & after.keys():
                changes.setdefault(service, []).append(after[service] - before[service])
    return {s: statistics.median(v) for s, v in changes.items()}


def _measured_energy(runs: list[Path]) -> dict[str, float]:
    changes: dict[str, list[float]] = {}
    for run in runs:
        for pair in json.loads((run / "report.json").read_text())["pairs"]:
            if pair.get("energy_inconclusive"):
                continue
            before, _ = _leg_energy_by_service(pair["baseline"])
            after, _ = _leg_energy_by_service(pair["candidate"])
            if before is None or after is None:
                continue
            for service in before.keys() & after.keys():
                changes.setdefault(service, []).append(after[service] - before[service])
    return {s: statistics.median(v) for s, v in changes.items()}


def _infer_host(
    devices: list[str], has_energy: bool, *, used_cycles: bool = False
) -> dict[str, Any]:
    device = next((d for d in devices if d), None)
    if device is None:
        return {
            "meter": "none",
            "metric_basis": "cpu_seconds",
            "scope": "cpu-only",
            "energy_attribution_basis": None,
            "device": "none",
        }
    if ":cpu-package+dram" in device:
        meter, scope = "rapl", "cpu-package+dram"
        basis = "cpu_seconds+rapl_joules" if has_energy else "cpu_seconds"
        attr = (
            ("cycle_weighted_rapl_attribution" if used_cycles else "cpu_share_rapl_attribution")
            if has_energy
            else None
        )
    elif ":cpu-package" in device:
        meter, scope = "rapl", "cpu-package"
        basis = "cpu_seconds+rapl_joules" if has_energy else "cpu_seconds"
        attr = (
            ("cycle_weighted_rapl_attribution" if used_cycles else "cpu_share_rapl_attribution")
            if has_energy
            else None
        )
    else:
        meter, scope = "windows-emi", "cpu-package"
        basis = "cpu_seconds+emi_joules" if has_energy else "cpu_seconds"
        attr = (
            ("cycle_weighted_emi_attribution" if used_cycles else "cpu_share_emi_attribution")
            if has_energy
            else None
        )
    return {
        "meter": meter,
        "metric_basis": basis,
        "scope": scope,
        "energy_attribution_basis": attr,
        "device": device,
    }


def _paired_dynamic_cpu_percent(pair: dict) -> dict[str, float]:
    """Paired candidate-vs-baseline idle-subtracted CPU % per service (never gross CPU %)."""
    explicit = pair.get("service_dynamic_cpu_change_percent")
    if isinstance(explicit, dict):
        return {s: float(v) for s, v in explicit.items() if v is not None}
    before = (pair.get("baseline") or {}).get("service_dynamic_cpu_seconds") or {}
    after = (pair.get("candidate") or {}).get("service_dynamic_cpu_seconds") or {}
    result: dict[str, float] = {}
    for service in before.keys() & after.keys():
        if before[service] > 0:
            result[service] = 100.0 * (after[service] / before[service] - 1.0)
    return result


def extract_run_stats(
    runs: list[Path],
    unchanged_runs: list[Path] | None = None,
    *,
    snapshot: bool = False,
) -> dict[str, Any]:
    """Extract deltas, baseline levels, joules/CPU ratio, host info, and dynamic CPU noise bands."""
    unchanged = list(unchanged_runs or [])
    cpu_delta = {} if snapshot else measured(runs)
    energy_delta = {} if snapshot else _measured_energy(runs)
    if not snapshot and unchanged:
        u_cpu = measured(unchanged)
        u_energy = _measured_energy(unchanged)
        cpu_delta = {s: v - u_cpu.get(s, 0.0) for s, v in cpu_delta.items()}
        energy_delta = {s: v - u_energy.get(s, 0.0) for s, v in energy_delta.items()}

    baseline_legs: list[tuple[dict, bool]] = []
    for run in runs:
        for pair in json.loads((run / "report.json").read_text())["pairs"]:
            inconclusive = bool(pair.get("energy_inconclusive"))
            baseline_legs.append((pair["baseline"], inconclusive))
            if snapshot and "candidate" in pair:
                baseline_legs.append((pair["candidate"], inconclusive))
    for run in unchanged:
        for pair in json.loads((run / "report.json").read_text())["pairs"]:
            inconclusive = bool(pair.get("energy_inconclusive"))
            baseline_legs.append((pair["baseline"], inconclusive))
            if "candidate" in pair:
                baseline_legs.append((pair["candidate"], inconclusive))

    svc_base_cpu: dict[str, list[float]] = {}
    svc_base_energy: dict[str, list[float]] = {}
    total_base_cpu: list[float] = []
    total_base_energy: list[float] = []
    ratios: list[float] = []
    devices: list[str] = []
    used_cycles_energy = False

    for leg, inconclusive in baseline_legs:
        if leg.get("device"):
            devices.append(leg["device"])
        cpu_map = leg.get("service_dynamic_cpu_seconds") or {}
        for service, value in cpu_map.items():
            svc_base_cpu.setdefault(service, []).append(value)
        leg_tot_cpu = leg.get("dynamic_cpu_seconds")
        if leg_tot_cpu is None and cpu_map:
            leg_tot_cpu = sum(cpu_map.values())
        if leg_tot_cpu is not None:
            total_base_cpu.append(leg_tot_cpu)
        if not inconclusive:
            energy_map, is_cycles = _leg_energy_by_service(leg)
            if energy_map:
                used_cycles_energy = used_cycles_energy or is_cycles
                for service, value in energy_map.items():
                    svc_base_energy.setdefault(service, []).append(value)
            leg_tot_energy = leg.get("dynamic_joules")
            if leg_tot_energy is not None:
                total_base_energy.append(leg_tot_energy)
                if leg_tot_cpu is not None and leg_tot_cpu > 0 and leg_tot_energy > 0:
                    ratios.append(leg_tot_energy / leg_tot_cpu)

    # Noise bands come strictly from paired idle-subtracted dynamic CPU % on unchanged pairs.
    noise_runs = unchanged or (runs if snapshot else [])
    svc_pct_changes: dict[str, list[float]] = {}
    unchanged_dyn_joules: list[float] = []
    control_dyn_joules: list[float] = []
    for run in noise_runs:
        for pair in json.loads((run / "report.json").read_text())["pairs"]:
            for service, pct in _paired_dynamic_cpu_percent(pair).items():
                svc_pct_changes.setdefault(service, []).append(abs(pct))
            if not pair.get("energy_inconclusive"):
                dj = (pair.get("change_percent") or {}).get("dynamic_joules")
                if dj is not None:
                    unchanged_dyn_joules.append(dj)
    if not snapshot:
        for run in runs:
            for pair in json.loads((run / "report.json").read_text())["pairs"]:
                if not pair.get("energy_inconclusive"):
                    dj = (pair.get("change_percent") or {}).get("dynamic_joules")
                    if dj is not None:
                        control_dyn_joules.append(dj)

    noise_bands: dict[str, float | None] = {}
    for service in svc_base_cpu:
        if service in svc_pct_changes:
            noise_bands[service] = max(svc_pct_changes[service])
        elif snapshot and len(svc_base_cpu[service]) >= 2:
            med = statistics.median(svc_base_cpu[service])
            noise_bands[service] = (
                max(abs(100.0 * (x / med - 1.0)) for x in svc_base_cpu[service])
                if med > 0
                else None
            )
        else:
            noise_bands[service] = None

    services_baseline = {}
    for service in sorted(svc_base_cpu):
        services_baseline[service] = {
            "dynamic_cpu_seconds": statistics.median(svc_base_cpu[service]),
            "dynamic_joules": statistics.median(svc_base_energy[service])
            if service in svc_base_energy
            else None,
            "noise_band_percent": noise_bands.get(service),
        }

    has_energy = bool(svc_base_energy) and (snapshot or bool(energy_delta))
    host_info = _infer_host(devices, has_energy, used_cycles=used_cycles_energy)
    host_device = host_info.pop("device")
    energy_qualified = False
    if host_info["meter"] != "none" and has_energy and len(unchanged_dyn_joules) >= 10:
        unchanged_ok = sum(abs(v) <= 5.0 for v in unchanged_dyn_joules) >= 0.9 * len(
            unchanged_dyn_joules
        )
        if snapshot:
            energy_qualified = unchanged_ok
        elif len(control_dyn_joules) >= 10:
            energy_qualified = unchanged_ok and sum(
                v > 5.0 for v in control_dyn_joules
            ) >= 0.9 * len(control_dyn_joules)

    return {
        "cpu_delta": cpu_delta,
        "energy_delta": energy_delta,
        "baseline_cpu": {s: v["dynamic_cpu_seconds"] for s, v in services_baseline.items()},
        "baseline_energy": {
            s: v["dynamic_joules"]
            for s, v in services_baseline.items()
            if v["dynamic_joules"] is not None
        },
        "baselines": {
            "total_dynamic_cpu_seconds": statistics.median(total_base_cpu)
            if total_base_cpu
            else None,
            "total_dynamic_joules": statistics.median(total_base_energy)
            if total_base_energy
            else None,
            "noise_band_basis": "paired_dynamic_cpu_percent",
            "services": services_baseline,
        },
        "joules_per_cpu_second": statistics.median(ratios) if ratios else None,
        "host": host_info,
        "host_device": host_device,
        "has_energy": has_energy,
        "energy_qualified": energy_qualified,
    }


def check_identifiability(rows: list[list[float]]) -> None:
    """Reject empty, underdetermined, or collinear feature matrices before NNLS fitting."""
    if not rows:
        raise ValueError(
            "Calibration matched zero services with exercised features; "
            "check workload_mix routes and service names."
        )
    scale = [max(abs(row[i]) for row in rows) for i in range(len(FEATURES))]
    active = [i for i, s in enumerate(scale) if s > 0]
    if not active:
        raise ValueError(
            "Calibration matched zero exercised features; check workload_mix routes and profiles."
        )
    names = ", ".join(FEATURES[i] for i in active)
    if len(rows) < len(active):
        raise ValueError(
            f"Underdetermined calibration: {len(rows)} observation(s) for {len(active)} active "
            f"features ({names}); add independently varied workload cases."
        )
    x = [[row[i] / scale[i] for i in active] for row in rows]
    n = len(active)
    gram = [[sum(r[a] * r[b] for r in x) for b in range(n)] for a in range(n)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda k: abs(gram[k][col]))
        if abs(gram[pivot][col]) < 1e-9 * len(rows):
            raise ValueError(
                f"Calibration features are collinear/indistinguishable ({names}); "
                "add independently varied workload cases (--mix / --runs)."
            )
        gram[col], gram[pivot] = gram[pivot], gram[col]
        for row_idx in range(col + 1, n):
            factor = gram[row_idx][col] / gram[col][col]
            gram[row_idx] = [v - factor * w for v, w in zip(gram[row_idx], gram[col])]


def _solve(rows: list[list[float]], targets: list[float], columns: list[int]) -> list[float] | None:
    """Column-scaled least squares on the chosen columns via normal equations; None when singular."""
    size = len(columns)
    scale = [max(abs(r[c]) for r in rows) or 1.0 for c in columns]
    scaled = [[r[c] / s for c, s in zip(columns, scale)] for r in rows]
    matrix = [
        [sum(r[a] * r[b] for r in scaled) for b in range(size)]
        + [sum(r[a] * t for r, t in zip(scaled, targets))]
        for a in range(size)
    ]
    for i in range(size):
        pivot = max(range(i, size), key=lambda k: abs(matrix[k][i]))
        if abs(matrix[pivot][i]) < 1e-12:
            return None
        matrix[i], matrix[pivot] = matrix[pivot], matrix[i]
        for k in range(size):
            if k != i:
                factor = matrix[k][i] / matrix[i][i]
                matrix[k] = [x - factor * y for x, y in zip(matrix[k], matrix[i])]
    return [matrix[i][size] / matrix[i][i] / scale[i] for i in range(size)]


def nnls(rows: list[list[float]], targets: list[float]) -> list[float]:
    """Exact non-negative least squares by trying every column subset (four features)."""
    best, weights = float("inf"), [0.0] * len(FEATURES)
    for size in range(len(FEATURES) + 1):
        for columns in itertools.combinations(range(len(FEATURES)), size):
            solution = _solve(rows, targets, list(columns)) if columns else []
            if solution is None or any(w < 0 for w in solution):
                continue
            candidate = [0.0] * len(FEATURES)
            for column, w in zip(columns, solution):
                candidate[column] = w
            error = sum(
                (sum(w * x for w, x in zip(candidate, r)) - t) ** 2 for r, t in zip(rows, targets)
            )
            if error < best - 1e-12:
                best, weights = error, candidate
    return weights


def spearman(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 3:
        return None

    def ranks(values: list[float]) -> list[float]:
        order = sorted(range(len(values)), key=values.__getitem__)
        result = [0.0] * len(values)
        i = 0
        while i < len(order):
            j = i
            while j + 1 < len(order) and math.isclose(
                values[order[j + 1]], values[order[i]], rel_tol=1e-12, abs_tol=1e-15
            ):
                j += 1
            for k in range(i, j + 1):
                result[order[k]] = (i + j) / 2
            i = j + 1
        return result

    a, b = ranks(xs), ranks(ys)
    ma, mb = statistics.mean(a), statistics.mean(b)
    top = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    bottom = (sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b)) ** 0.5
    return top / bottom if bottom else None


def _mix_sha256(mix: dict) -> str:
    canonical = {
        "requests": mix.get("requests", {}),
        "databases": mix.get("databases", {}),
    }
    return hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _unchecked_drift(tolerance_percent: float = DEFAULT_DRIFT_TOLERANCE_PERCENT) -> dict[str, Any]:
    return {
        "status": "unchecked",
        "predicted_cpu_change_percent": None,
        "measured_cpu_change_percent": None,
        "predicted_energy_change_percent": None,
        "measured_energy_change_percent": None,
        "tolerance_percent": tolerance_percent,
        "recalibration_needed": False,
        "reason": None,
    }


def _incompatible_drift(reason: str, tolerance_percent: float) -> dict[str, Any]:
    return {
        "status": "incompatible",
        "predicted_cpu_change_percent": None,
        "measured_cpu_change_percent": None,
        "predicted_energy_change_percent": None,
        "measured_energy_change_percent": None,
        "tolerance_percent": tolerance_percent,
        "recalibration_needed": True,
        "reason": reason,
    }


def _runs_host_identity(runs: list[Path]) -> dict[str, Any]:
    devices: list[str] = []
    has_energy = False
    for run in runs:
        for pair in json.loads((run / "report.json").read_text())["pairs"]:
            inconclusive = bool(pair.get("energy_inconclusive"))
            for side in ("baseline", "candidate"):
                leg = pair.get(side) or {}
                if leg.get("device"):
                    devices.append(leg["device"])
                if not inconclusive and leg.get("dynamic_joules") is not None:
                    has_energy = True
    return _infer_host(devices, has_energy)


def check_drift(
    previous_profile: dict,
    diff_report: dict,
    measured_runs: list[Path],
    *,
    current_mix: dict | None = None,
    current_provenance: dict[str, str] | None = None,
    baseline_revision: str | None = None,
    current_revision: str | None = None,
    drift_candidate_revision: str | None = None,
    route_inventory: list[tuple[str, str, str]] | None = None,
    tolerance_percent: float = DEFAULT_DRIFT_TOLERANCE_PERCENT,
) -> dict[str, Any]:
    """Compare previous calibration profile against measured week-over-week runs after verifying provenance and revisions."""
    prev_prov = previous_profile.get("provenance") or {}
    prev_rev = prev_prov.get("source_revision") or previous_profile.get("calibration_revision")
    if not isinstance(prev_rev, str) or not _SHA_RE.match(prev_rev):
        return _incompatible_drift(
            f"Previous calibration profile has invalid source_revision {prev_rev!r}",
            tolerance_percent,
        )
    if baseline_revision is not None and baseline_revision != prev_rev:
        return _incompatible_drift(
            f"Baseline revision {baseline_revision} does not match previous profile revision {prev_rev}",
            tolerance_percent,
        )

    expected_cand = drift_candidate_revision or current_revision
    if not isinstance(expected_cand, str) or not _SHA_RE.match(expected_cand):
        return _incompatible_drift(
            f"Drift candidate revision is missing or invalid ({expected_cand!r})",
            tolerance_percent,
        )

    if expected_cand == prev_rev:
        return _incompatible_drift(
            f"Drift candidate revision ({expected_cand}) must differ from previous baseline revision",
            tolerance_percent,
        )

    energy_diff = _energy_report_from_diff(diff_report)
    if not energy_diff:
        return _incompatible_drift(
            "Drift diff report does not contain an energy pillar report",
            tolerance_percent,
        )
    diff_base = energy_diff.get("baseline_revision")
    diff_cand = energy_diff.get("source_revision")
    if diff_base != prev_rev or diff_cand != expected_cand:
        return _incompatible_drift(
            f"Drift diff report revisions ({diff_base!r} -> {diff_cand!r}) do not match "
            f"expected ({prev_rev!r} -> {expected_cand!r})",
            tolerance_percent,
        )

    mix = previous_profile.get("workload_mix")
    if current_mix is not None:
        prev_mix_hash = prev_prov.get("workload_mix_sha256")
        if prev_mix_hash and _mix_sha256(current_mix) != prev_mix_hash:
            return _incompatible_drift(
                "Workload mix changed since previous calibration profile",
                tolerance_percent,
            )
        if not prev_mix_hash and mix and _mix_sha256(current_mix) != _mix_sha256(mix):
            return _incompatible_drift(
                "Workload mix changed since previous calibration profile",
                tolerance_percent,
            )

    if current_provenance is not None:
        for field in ("application", "deployment", "workload"):
            prev_val = prev_prov.get(field)
            curr_val = current_provenance.get(field)
            if (
                prev_val
                and curr_val
                and prev_val != "unknown"
                and curr_val != "unknown"
                and prev_val != curr_val
            ):
                return _incompatible_drift(
                    f"Profile {field} mismatch ({prev_val!r} vs {curr_val!r})",
                    tolerance_percent,
                )

    if not measured_runs:
        return _incompatible_drift(
            "Drift check requires measured energy-test runs", tolerance_percent
        )

    for run in measured_runs:
        run_doc = json.loads((run / "report.json").read_text())
        run_base, run_cand = _run_revisions(run, run_doc)
        if run_base != prev_rev or run_cand != expected_cand:
            return _incompatible_drift(
                f"Measured run {run.name} revisions ({run_base!r} -> {run_cand!r}) do not match "
                f"expected ({prev_rev!r} -> {expected_cand!r})",
                tolerance_percent,
            )

    prev_host = previous_profile.get("host") or {}
    if prev_host:
        meas_host = _runs_host_identity(measured_runs)
        if (prev_host.get("meter") and prev_host.get("meter") != meas_host["meter"]) or (
            prev_host.get("scope") and prev_host.get("scope") != meas_host["scope"]
        ):
            return _incompatible_drift(
                f"Measurement meter/scope mismatch ({prev_host.get('meter')}/{prev_host.get('scope')} "
                f"vs {meas_host['meter']}/{meas_host['scope']})",
                tolerance_percent,
            )

    n = previous_profile.get("n", 1.0)
    unit_costs = previous_profile.get("unit_costs") or {}
    cpu_unit = unit_costs.get("cpu_seconds") or previous_profile.get("cpu_seconds_per_unit")
    joule_unit = unit_costs.get("dynamic_joules")
    baselines = previous_profile.get("baselines") or {}
    base_cpu = baselines.get("total_dynamic_cpu_seconds")
    base_joules = baselines.get("total_dynamic_joules")

    if not mix or not cpu_unit:
        return _incompatible_drift(
            "Previous calibration profile lacks workload_mix or cpu_seconds unit_costs",
            tolerance_percent,
        )

    inv = _extract_route_inventory(
        report=diff_report, profile_doc=previous_profile, explicit=route_inventory
    )
    rows = exercised(diff_report, mix, n, route_inventory=inv)
    has_nonzero_delta = any(abs(r[f]) > 0 for r in rows.values() for f in FEATURES)
    delta_cpu = sum(sum(cpu_unit[f] * r[f] for f in FEATURES) for r in rows.values())
    pred_cpu = (
        100.0 * delta_cpu / base_cpu if has_nonzero_delta and base_cpu and base_cpu > 0 else None
    )

    pred_energy = None
    if has_nonzero_delta and joule_unit and base_joules and base_joules > 0:
        delta_joules = sum(sum(joule_unit[f] * r[f] for f in FEATURES) for r in rows.values())
        pred_energy = 100.0 * delta_joules / base_joules

    meas_cpu_vals: list[float] = []
    meas_energy_vals: list[float] = []
    measured_services: set[str] = set()
    for run in measured_runs:
        run_doc = json.loads((run / "report.json").read_text())
        measured_services.update(_run_measured_services(run_doc))
        for pair in run_doc["pairs"]:
            cpu_pct = _pair_dynamic_cpu_change_percent(pair)
            if cpu_pct is not None:
                meas_cpu_vals.append(cpu_pct)
            cp = pair.get("change_percent") or {}
            if not pair.get("energy_inconclusive") and cp.get("dynamic_joules") is not None:
                meas_energy_vals.append(float(cp["dynamic_joules"]))

    profile_services = _calibrated_services(baselines)
    affected_services = {s for s, r in rows.items() if any(abs(r[f]) > 0 for f in FEATURES)}
    if not profile_services:
        return _incompatible_drift(
            "Previous calibration profile lacks positive per-service dynamic CPU baselines",
            tolerance_percent,
        )
    if not measured_services:
        return _incompatible_drift(
            "Drift runs lack finite per-service dynamic CPU measurements",
            tolerance_percent,
        )
    if not (profile_services & affected_services & measured_services):
        return _incompatible_drift(
            "Drift check requires at least one calibrated, affected service with finite paired dynamic CPU measurements",
            tolerance_percent,
        )

    if pred_cpu is None or not meas_cpu_vals:
        return _incompatible_drift(
            "Drift check requires matched non-zero static delta and dynamic_cpu_seconds measurements",
            tolerance_percent,
        )

    meas_cpu = statistics.median(meas_cpu_vals)
    meas_energy = statistics.median(meas_energy_vals) if meas_energy_vals else None

    comparisons = [
        (p, m)
        for p, m in ((pred_cpu, meas_cpu), (pred_energy, meas_energy))
        if p is not None and m is not None
    ]
    drifted = any(
        abs(pred - meas) > tolerance_percent
        or (abs(pred) > 5.0 and abs(meas) > 5.0 and ((pred > 0) != (meas > 0)))
        for pred, meas in comparisons
    )
    return {
        "status": "drift_detected" if drifted else "ok",
        "predicted_cpu_change_percent": pred_cpu,
        "measured_cpu_change_percent": meas_cpu,
        "predicted_energy_change_percent": pred_energy,
        "measured_energy_change_percent": meas_energy,
        "tolerance_percent": tolerance_percent,
        "recalibration_needed": drifted,
        "reason": "Predicted vs measured change exceeded tolerance or inverted sign"
        if drifted
        else None,
    }


def validate_held_out(
    profile_doc: dict,
    held_out_report: dict,
    held_out_runs: list[Path],
    *,
    route_inventory: list[tuple[str, str, str]] | None = None,
    tolerance_percent: float = DEFAULT_DRIFT_TOLERANCE_PERCENT,
    min_effect_percent: float = 1.0,
) -> dict[str, Any]:
    """Validate newly fitted CPU unit costs on a matched, dynamic-CPU held-out pair."""
    mix = profile_doc["workload_mix"]
    n = profile_doc["n"]
    cpu_unit = profile_doc["unit_costs"]["cpu_seconds"]
    baselines = profile_doc.get("baselines") or {}
    base_cpu = baselines.get("total_dynamic_cpu_seconds")
    profile_services = _calibrated_services(baselines)
    prov = profile_doc.get("provenance") or {}
    profile_rev = prov.get("source_revision") or profile_doc.get("calibration_revision")

    def failed(
        reason: str,
        pred: float | None = None,
        meas: float | None = None,
    ) -> dict[str, Any]:
        return {
            "status": "failed",
            "predicted_cpu_change_percent": pred,
            "measured_cpu_change_percent": meas,
            "tolerance_percent": tolerance_percent,
            "reason": reason,
        }

    if not isinstance(profile_rev, str) or not _SHA_RE.match(profile_rev):
        return failed(f"Profile has invalid calibration revision ({profile_rev!r})")
    if not held_out_runs:
        return failed("Held-out validation requires measured energy-test runs")
    if not profile_services:
        return failed("Calibration profile lacks positive per-service dynamic CPU baselines")

    inv = _extract_route_inventory(
        report=held_out_report, profile_doc=profile_doc, explicit=route_inventory
    )
    rows = exercised(held_out_report, mix, n, route_inventory=inv)
    affected_services = {s for s, r in rows.items() if any(abs(r[f]) > 0 for f in FEATURES)}
    if not affected_services:
        return failed("Held-out diff has no matched non-zero static feature deltas")

    delta_cpu = sum(sum(cpu_unit[f] * r[f] for f in FEATURES) for r in rows.values())
    pred_cpu = 100.0 * delta_cpu / base_cpu if base_cpu and base_cpu > 0 else None
    if pred_cpu is None or abs(pred_cpu) < min_effect_percent:
        return failed(
            f"Held-out predicted CPU change ({pred_cpu}) is below minimum measurable effect ({min_effect_percent}%)",
            pred=pred_cpu,
        )

    meas_cpu_vals: list[float] = []
    measured_services: set[str] = set()
    run_revs: list[tuple[str, str | None, str | None]] = []
    for run in held_out_runs:
        run_doc = json.loads((run / "report.json").read_text())
        b_rev, c_rev = _run_revisions(run, run_doc)
        run_revs.append((run.name, b_rev, c_rev))
        measured_services.update(_run_measured_services(run_doc))
        for pair in run_doc["pairs"]:
            cpu_pct = _pair_dynamic_cpu_change_percent(pair)
            if cpu_pct is not None:
                meas_cpu_vals.append(cpu_pct)

    energy_row = _energy_report_from_diff(held_out_report)
    diff_base = energy_row.get("baseline_revision") if energy_row else None
    diff_cand = energy_row.get("source_revision") if energy_row else None
    if (
        not isinstance(diff_base, str)
        or not _SHA_RE.match(diff_base)
        or not isinstance(diff_cand, str)
        or not _SHA_RE.match(diff_cand)
        or diff_base == diff_cand
    ):
        return failed(
            f"Held-out diff report lacks valid distinct 40-char revisions ({diff_base!r} -> {diff_cand!r})",
            pred=pred_cpu,
        )
    if diff_base != profile_rev:
        return failed(
            f"Held-out baseline revision ({diff_base}) does not match profile calibration revision ({profile_rev})",
            pred=pred_cpu,
        )
    for run_name, b_rev, c_rev in run_revs:
        if (
            not isinstance(b_rev, str)
            or not isinstance(c_rev, str)
            or not _SHA_RE.match(b_rev)
            or not _SHA_RE.match(c_rev)
            or b_rev != diff_base
            or c_rev != diff_cand
        ):
            return failed(
                f"Held-out run {run_name} revisions ({b_rev!r} -> {c_rev!r}) do not match "
                f"held-out diff ({diff_base!r} -> {diff_cand!r})",
                pred=pred_cpu,
            )

    if not meas_cpu_vals:
        return failed(
            "Held-out runs lack dynamic_cpu_seconds measurements (gross cpu_seconds alone cannot validate fit)",
            pred=pred_cpu,
        )
    if not measured_services:
        return failed(
            "Held-out runs lack finite per-service dynamic CPU measurements",
            pred=pred_cpu,
        )
    if not (profile_services & affected_services & measured_services):
        return failed(
            "Held-out validation requires at least one calibrated, affected service with finite paired dynamic CPU measurements",
            pred=pred_cpu,
        )

    meas_cpu = statistics.median(meas_cpu_vals)
    if abs(meas_cpu) < min_effect_percent:
        return failed(
            f"Held-out measured dynamic CPU change ({meas_cpu:.2f}%) is below minimum measurable effect ({min_effect_percent}%)",
            pred=pred_cpu,
            meas=meas_cpu,
        )
    if (pred_cpu > 0) != (meas_cpu > 0):
        return failed(
            "Held-out predicted vs measured dynamic CPU direction disagreed",
            pred=pred_cpu,
            meas=meas_cpu,
        )
    if abs(pred_cpu - meas_cpu) > tolerance_percent:
        return failed(
            f"Held-out error {abs(pred_cpu - meas_cpu):.2f}% exceeded tolerance {tolerance_percent}%",
            pred=pred_cpu,
            meas=meas_cpu,
        )
    return {
        "status": "passed",
        "predicted_cpu_change_percent": pred_cpu,
        "measured_cpu_change_percent": meas_cpu,
        "tolerance_percent": tolerance_percent,
        "reason": None,
    }


def _merge_mixes(mixes: list[dict]) -> dict[str, Any]:
    requests: dict[str, int] = {}
    databases: dict[str, Any] = {}
    for mix in mixes:
        for key, count in mix.get("requests", {}).items():
            requests.setdefault(key, count)
        for db, users in mix.get("databases", {}).items():
            if db not in databases:
                databases[db] = users
            elif databases[db] != "*" and isinstance(users, list):
                databases[db] = sorted(set(databases[db]) | set(users))
            elif users == "*":
                databases[db] = "*"
    return {"requests": requests, "databases": databases}


def _build_profile_document(
    *,
    fit_mode: str,
    n: float,
    n_range: tuple[float, float],
    points: list[tuple[str, list[float], float]],
    energy_points: list[tuple[str, list[float], float]],
    weights: list[float],
    energy_weights: list[float] | None,
    predicted: list[float],
    mix: dict[str, Any],
    baselines: dict[str, Any],
    joules_per_cpu_second: float | None,
    host: dict[str, Any],
    host_device: str,
    energy_qualified: bool,
    limit: str,
    calibration_revision: str = "unknown",
    application: str = "unknown",
    deployment: str = "default",
    workload: str = "default",
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    drift: dict[str, Any] | None = None,
    held_out: tuple[dict, list[Path]] | None = None,
    held_out_tolerance: float = DEFAULT_DRIFT_TOLERANCE_PERCENT,
    route_inventory: list[tuple[str, str, str]] | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    agree = [(pr > 0) == (p[2] > 0) for pr, p in zip(predicted, points) if pr or p[2]]
    sp = spearman(predicted, [p[2] for p in points])
    da = sum(agree) / len(agree) if agree else None
    cpu_costs = dict(zip(FEATURES, weights))
    energy_costs = dict(zip(FEATURES, energy_weights)) if energy_weights is not None else None
    doc: dict[str, Any] = {
        "schema_version": 1,
        "created_at": created_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "max_age_days": max_age_days,
        "calibration_revision": calibration_revision,
        "provenance": {
            "application": application,
            "deployment": deployment,
            "workload": workload,
            "workload_mix_sha256": _mix_sha256(mix),
            "source_revision": calibration_revision,
            "measurement_scope": host["scope"],
            "meter": host["meter"],
            "host_device": host_device,
        },
        "host": host,
        "n": n,
        "n_range": [n_range[0], n_range[1]],
        "unit_costs": {
            "cpu_seconds": cpu_costs,
            "dynamic_joules": energy_costs,
        },
        "joules_per_cpu_second": joules_per_cpu_second,
        "workload_mix": {
            "requests": mix.get("requests", {}),
            "databases": mix.get("databases", {}),
        },
        "baselines": baselines,
        "quality": {
            "fit_mode": fit_mode,
            "points": len(points),
            "energy_points": len(energy_points),
            "spearman": sp,
            "direction_agreement": da,
            "energy_qualified": energy_qualified,
            "held_out_validated": False,
            "held_out": {
                "status": "unchecked",
                "predicted_cpu_change_percent": None,
                "measured_cpu_change_percent": None,
                "tolerance_percent": held_out_tolerance,
                "reason": None,
            },
        },
        "drift": drift or _unchecked_drift(),
        # Legacy fields preserved for backward compatibility with existing scripts and tests.
        "cpu_seconds_per_unit": cpu_costs,
        "points": [
            {
                "service": p[0],
                "features": dict(zip(FEATURES, p[1])),
                "measured_cpu_seconds": p[2],
                "predicted_cpu_seconds": pr,
            }
            for p, pr in zip(points, predicted)
        ],
        "spearman": sp,
        "direction_agreement": da,
        "limit": limit,
    }
    if route_inventory:
        doc["route_inventory"] = [[s, m, p] for s, m, p in sorted(set(route_inventory))]
    if held_out is not None:
        held_out_info = validate_held_out(
            doc,
            held_out[0],
            held_out[1],
            route_inventory=route_inventory,
            tolerance_percent=held_out_tolerance,
        )
        doc["quality"]["held_out"] = held_out_info
        doc["quality"]["held_out_validated"] = held_out_info["status"] == "passed"
    return doc


def calibrate(
    subjects: list[tuple[dict, dict, list[Path], list[Path]]],
    n: float,
    *,
    n_range: tuple[float, float] | None = None,
    calibration_revision: str = "unknown",
    application: str = "unknown",
    deployment: str = "default",
    workload: str = "default",
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    drift: dict[str, Any] | None = None,
    held_out: tuple[dict, list[Path]] | None = None,
    held_out_tolerance: float = DEFAULT_DRIFT_TOLERANCE_PERCENT,
    energy_qualified_override: bool | None = None,
    created_at: str | None = None,
) -> dict:
    """Delta-mode calibration from MAZE change-pair reports and energy-test control/unchanged runs."""
    points: list[tuple[str, list[float], float]] = []
    energy_points: list[tuple[str, list[float], float]] = []
    merged_services: dict[str, Any] = {}
    total_cpu_parts: list[float] = []
    total_energy_parts: list[float] = []
    ratios: list[float] = []
    hosts: list[dict[str, Any]] = []
    host_devices: list[str] = []
    energy_flags: list[bool] = []

    for report, mix, control, unchanged in subjects:
        static = exercised(report, mix, n)
        stats = extract_run_stats(control, unchanged, snapshot=False)
        for service, row in static.items():
            if service in stats["cpu_delta"]:
                points.append((service, [row[f] for f in FEATURES], stats["cpu_delta"][service]))
            if service in stats["energy_delta"]:
                energy_points.append(
                    (service, [row[f] for f in FEATURES], stats["energy_delta"][service])
                )
        merged_services.update(stats["baselines"]["services"])
        if stats["baselines"]["total_dynamic_cpu_seconds"] is not None:
            total_cpu_parts.append(stats["baselines"]["total_dynamic_cpu_seconds"])
        if stats["baselines"]["total_dynamic_joules"] is not None:
            total_energy_parts.append(stats["baselines"]["total_dynamic_joules"])
        if stats["joules_per_cpu_second"] is not None:
            ratios.append(stats["joules_per_cpu_second"])
        hosts.append(stats["host"])
        host_devices.append(stats["host_device"])
        energy_flags.append(stats["energy_qualified"])

    subj_inventory = sorted(
        {r for report, _, _, _ in subjects for r in _extract_route_inventory(report=report)}
    )

    check_identifiability([p[1] for p in points])
    weights = nnls([p[1] for p in points], [p[2] for p in points])
    if all(w <= 0 for w in weights):
        raise ValueError(
            "Calibration fitted all-zero CPU unit costs; refusing to emit a zero-impact profile."
        )
    predicted = [sum(w * x for w, x in zip(weights, p[1])) for p in points]

    energy_weights = None
    if energy_points:
        check_identifiability([p[1] for p in energy_points])
        energy_weights = nnls([p[1] for p in energy_points], [p[2] for p in energy_points])
        if all(w <= 0 for w in energy_weights):
            raise ValueError("Calibration fitted all-zero energy unit costs.")

    host = next(
        (h for h in hosts if h["meter"] != "none"),
        hosts[0]
        if hosts
        else {
            "meter": "none",
            "metric_basis": "cpu_seconds",
            "scope": "cpu-only",
            "energy_attribution_basis": None,
        },
    )
    host_device = next((d for d in host_devices if d != "none"), "none")
    qualified = (
        energy_qualified_override
        if energy_qualified_override is not None
        else (bool(energy_flags) and all(energy_flags))
    )
    low_n = n
    high_n = max(n, n_range[1]) if n_range else max(n, 10.0)
    if n_range is not None:
        low_n, high_n = n_range
    return _build_profile_document(
        fit_mode="delta",
        n=n,
        n_range=(low_n, high_n),
        points=points,
        energy_points=energy_points,
        weights=weights,
        energy_weights=energy_weights,
        predicted=predicted,
        mix=_merge_mixes([m for _, m, _, _ in subjects]),
        baselines={
            "total_dynamic_cpu_seconds": sum(total_cpu_parts) if total_cpu_parts else None,
            "total_dynamic_joules": sum(total_energy_parts) if total_energy_parts else None,
            "noise_band_basis": "paired_dynamic_cpu_percent",
            "services": merged_services,
        },
        joules_per_cpu_second=statistics.median(ratios) if ratios else None,
        host=host,
        host_device=host_device,
        energy_qualified=qualified,
        limit=f"Fitted on {len(points)} services from {len(subjects)} known changes with {len(FEATURES)} weights; "
        "no whole change is held out, so this ranks services and is not a qualified energy model.",
        calibration_revision=calibration_revision,
        application=application,
        deployment=deployment,
        workload=workload,
        max_age_days=max_age_days,
        drift=drift,
        held_out=held_out,
        held_out_tolerance=held_out_tolerance,
        route_inventory=subj_inventory or None,
        created_at=created_at,
    )


def calibrate_snapshot(
    profiles_doc: dict,
    mix: dict,
    runs: list[Path],
    *,
    extra_cases: list[tuple[dict, list[Path]]] | None = None,
    unchanged_runs: list[Path] | None = None,
    n: float = 1.0,
    n_range: tuple[float, float] | None = None,
    calibration_revision: str = "unknown",
    application: str = "unknown",
    deployment: str = "default",
    workload: str = "default",
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    drift: dict[str, Any] | None = None,
    held_out: tuple[dict, list[Path]] | None = None,
    held_out_tolerance: float = DEFAULT_DRIFT_TOLERANCE_PERCENT,
    energy_qualified_override: bool | None = None,
    created_at: str | None = None,
) -> dict:
    """Snapshot-mode calibration from MAZE operation profiles and one or more perf-test cases."""
    all_cases = [(mix, runs), *(extra_cases or [])]
    points: list[tuple[str, list[float], float]] = []
    energy_points: list[tuple[str, list[float], float]] = []
    primary_stats: dict[str, Any] | None = None

    for idx, (case_mix, case_runs) in enumerate(all_cases):
        static = exercised_from_profiles(profiles_doc, case_mix, n)
        stats = extract_run_stats(case_runs, unchanged_runs if idx == 0 else None, snapshot=True)
        if idx == 0:
            primary_stats = stats
        for service, row in sorted(static.items()):
            feats = [row[f] for f in FEATURES]
            if service in stats["baseline_cpu"]:
                points.append((service, feats, stats["baseline_cpu"][service]))
            if service in stats["baseline_energy"]:
                energy_points.append((service, feats, stats["baseline_energy"][service]))

    assert primary_stats is not None
    check_identifiability([p[1] for p in points])
    weights = nnls([p[1] for p in points], [p[2] for p in points])
    if all(w <= 0 for w in weights):
        raise ValueError(
            "Calibration fitted all-zero CPU unit costs; refusing to emit a zero-impact profile."
        )
    predicted = [sum(w * x for w, x in zip(weights, p[1])) for p in points]

    energy_weights = None
    if energy_points:
        check_identifiability([p[1] for p in energy_points])
        energy_weights = nnls([p[1] for p in energy_points], [p[2] for p in energy_points])
        if all(w <= 0 for w in energy_weights):
            raise ValueError("Calibration fitted all-zero energy unit costs.")

    low_n, high_n = n_range if n_range is not None else (n, max(n, 10.0))
    qualified = (
        energy_qualified_override
        if energy_qualified_override is not None
        else primary_stats["energy_qualified"]
    )
    snap_inventory = _extract_route_inventory(profiles_doc=profiles_doc)
    return _build_profile_document(
        fit_mode="snapshot",
        n=n,
        n_range=(low_n, high_n),
        points=points,
        energy_points=energy_points,
        weights=weights,
        energy_weights=energy_weights,
        predicted=predicted,
        mix=mix,
        baselines=primary_stats["baselines"],
        joules_per_cpu_second=primary_stats["joules_per_cpu_second"],
        host=primary_stats["host"],
        host_device=primary_stats["host_device"],
        energy_qualified=qualified,
        limit=(
            f"Snapshot fit on {len(points)} service-case points from {len(all_cases)} workload "
            f"case(s) with {len(FEATURES)} weights."
        ),
        calibration_revision=calibration_revision,
        application=application,
        deployment=deployment,
        workload=workload,
        max_age_days=max_age_days,
        drift=drift,
        held_out=held_out,
        held_out_tolerance=held_out_tolerance,
        route_inventory=snap_inventory or None,
        created_at=created_at,
    )


def estimate(report: dict, mix: dict, weights: dict) -> list[dict]:
    """Estimated CPU-second change per service, highest first, from fitted weights."""
    inv = _extract_route_inventory(report=report, profile_doc=weights)
    rows = exercised(report, mix, weights["n"], route_inventory=inv)
    unit = (weights.get("unit_costs") or {}).get("cpu_seconds") or weights["cpu_seconds_per_unit"]
    ranked = [
        {"service": s, "estimated_cpu_seconds": sum(unit[f] * r[f] for f in FEATURES)}
        for s, r in rows.items()
    ]
    return sorted(
        (r for r in ranked if r["estimated_cpu_seconds"]), key=lambda r: -r["estimated_cpu_seconds"]
    )


_FEATURE_LABELS = {
    "requests": "Cross-service HTTP requests",
    "data_accesses": "Database / data operations",
    "statements": "Code statements executed",
    "database": "Database server work (per query)",
}

_VALIDATION_STATUS_LABELS = {
    "passed": "Passed",
    "ok": "Passed",
    "failed": "Failed",
    "drift_detected": "Drift detected (re-calibrate)",
    "incompatible": "Baseline mismatch",
    "unchecked": "Not run",
}


def format_markdown_summary(profile: dict) -> str:
    """Render a calibration-profile.json dict into a human-readable Markdown summary."""
    prov = profile.get("provenance") or {}
    host = profile.get("host") or {}
    quality = profile.get("quality") or {}
    held_out = quality.get("held_out") or {}
    drift = profile.get("drift") or {}
    baselines = profile.get("baselines") or {}
    unit_costs = profile.get("unit_costs") or {}
    cpu_costs = unit_costs.get("cpu_seconds") or profile.get("cpu_seconds_per_unit") or {}
    energy_costs = unit_costs.get("dynamic_joules")

    app = prov.get("application") or "unknown"
    deployment = prov.get("deployment") or "default"
    workload = prov.get("workload") or "default"
    rev = profile.get("calibration_revision") or "unknown"
    rev_short = rev[:12] if rev != "unknown" else rev
    n_range = profile.get("n_range") or [profile.get("n", 1.0), profile.get("n", 1.0)]
    max_age_days = profile.get("max_age_days", DEFAULT_MAX_AGE_DAYS)
    meter = host.get("meter") or "none"
    scope = host.get("scope") or "cpu-only"
    basis_str = (
        f"CPU time and metered energy ({meter}, {scope})" if meter != "none" else "CPU time only"
    )

    lines = [
        f"### Calibration for `{app}`",
        "",
        f"Deployment `{deployment}`, workload `{workload}`, revision `{rev_short}`.",
        f"Loop sizes from {n_range[0]:g} to {n_range[1]:g}. Profile expires after {max_age_days} days.",
        f"Measurements: {basis_str}.",
        "",
        "#### Fit and validation",
        "",
        "| Check | Result | Details |",
        "| --- | --- | --- |",
    ]

    fit_mode = "Snapshot" if quality.get("fit_mode") == "snapshot" else "Paired delta"
    points = quality.get("points", 0)
    sp = quality.get("spearman")
    da = quality.get("direction_agreement")
    sample_label = "sample" if points == 1 else "samples"
    fit_parts = [f"{fit_mode} fit using {points} service {sample_label}"]
    if sp is not None:
        fit_parts.append(f"Spearman correlation {sp:.2f}")
    if da is not None:
        fit_parts.append(f"direction agreement {100 * da:.0f}%")
    lines.append(f"| Model fit | Fitted | {'; '.join(fit_parts)} |")

    ho_status = held_out.get("status", "unchecked")
    ho_label = _VALIDATION_STATUS_LABELS.get(ho_status, ho_status)
    ho_details = []
    if (
        held_out.get("predicted_cpu_change_percent") is not None
        and held_out.get("measured_cpu_change_percent") is not None
    ):
        ho_details.append(
            f"predicted {held_out['predicted_cpu_change_percent']:+.1f}% vs measured {held_out['measured_cpu_change_percent']:+.1f}%"
        )
    if held_out.get("reason"):
        ho_details.append(str(held_out["reason"]))
    lines.append(
        f"| Held-out validation | {ho_label} | {'; '.join(ho_details) or 'None recorded'} |"
    )

    dr_status = drift.get("status", "unchecked")
    dr_label = _VALIDATION_STATUS_LABELS.get(dr_status, dr_status)
    dr_details = []
    if (
        drift.get("predicted_cpu_change_percent") is not None
        and drift.get("measured_cpu_change_percent") is not None
    ):
        dr_details.append(
            f"predicted {drift['predicted_cpu_change_percent']:+.1f}% vs measured {drift['measured_cpu_change_percent']:+.1f}%"
        )
    if drift.get("reason"):
        dr_details.append(str(drift["reason"]))
    lines.append(
        f"| Week-over-week drift | {dr_label} | {'; '.join(dr_details) or 'None recorded'} |"
    )

    suppression_on = bool(quality.get("held_out_validated")) and not bool(
        drift.get("recalibration_needed")
    )
    lines.append(
        f"| Noise-based warning suppression | {'Eligible while profile is current' if suppression_on else 'Disabled'} | "
        f"{'MAZE can downgrade eligible CPU changes that fall within normal run-to-run variation.' if suppression_on else 'MAZE requires successful held-out validation and a profile that does not need recalibration.'} |"
    )

    lines += ["", "#### Fitted costs per operation", ""]
    has_energy_costs = isinstance(energy_costs, dict)
    if has_energy_costs:
        lines += [
            "| Work Category | CPU Cost per Unit | Energy Cost per Unit |",
            "| --- | --- | --- |",
        ]
    else:
        lines += ["| Work Category | CPU Cost per Unit |", "| --- | --- |"]
    for feat in FEATURES:
        label = _FEATURE_LABELS.get(feat, feat)
        cpu_w = float(cpu_costs.get(feat, 0.0))
        cpu_str = f"{cpu_w * 1000:.3f} ms" if cpu_w > 0 else "No fitted cost"
        if has_energy_costs:
            e_w = float(energy_costs.get(feat, 0.0))
            e_str = f"{e_w * 1000:.2f} mJ" if e_w > 0 else "No fitted cost"
            lines.append(f"| {label} | {cpu_str} | {e_str} |")
        else:
            lines.append(f"| {label} | {cpu_str} |")

    svc_baselines = baselines.get("services") or {}
    if svc_baselines:
        has_svc_energy = any((row.get("dynamic_joules") or 0) > 0 for row in svc_baselines.values())
        lines += ["", "#### Service baselines and run-to-run variation", ""]
        if has_svc_energy:
            lines += [
                "| Service | Active CPU Baseline (s) | Active Energy Baseline (J) | Typical CPU variation |",
                "| --- | --- | --- | --- |",
            ]
        else:
            lines += [
                "| Service | Active CPU Baseline (s) | Typical CPU variation |",
                "| --- | --- | --- |",
            ]
        for svc, row in sorted(svc_baselines.items()):
            cpu_b = row.get("dynamic_cpu_seconds")
            cpu_s = f"{cpu_b:.2f} s" if cpu_b is not None else "n/a"
            noise = row.get("noise_band_percent")
            noise_s = f"±{noise:.1f}%" if noise is not None else "unknown"
            if has_svc_energy:
                e_b = row.get("dynamic_joules")
                e_s = f"{e_b:.1f} J" if e_b is not None else "n/a"
                lines.append(f"| {svc} | {cpu_s} | {e_s} | {noise_s} |")
            else:
                lines.append(f"| {svc} | {cpu_s} | {noise_s} |")

    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--pair", action="append", type=Path, help="MAZE diff report.json (delta mode)"
    )
    parser.add_argument(
        "--control",
        action="append",
        nargs="+",
        type=Path,
        help="Control energy-test run dirs (delta mode)",
    )
    parser.add_argument("--profiles", type=Path, help="MAZE energy_profiles JSON (snapshot mode)")
    parser.add_argument(
        "--runs",
        action="append",
        nargs="+",
        type=Path,
        help="Baseline/perf energy-test run dirs (snapshot mode, once per --mix)",
    )
    parser.add_argument(
        "--mix", action="append", type=Path, required=True, help="Observed workload mix JSON"
    )
    parser.add_argument(
        "--unchanged",
        action="append",
        nargs="+",
        type=Path,
        help="Unchanged energy-test run dirs for noise bands",
    )
    parser.add_argument("--n", type=float, default=1.0)
    parser.add_argument(
        "--n-high",
        type=float,
        default=None,
        help="Upper bound of n_range for loop-amplified PR ranges (default: max(n, 10))",
    )
    parser.add_argument(
        "--revision",
        default=None,
        help="40-char git revision SHA recorded in the calibration profile",
    )
    parser.add_argument(
        "--application", default=None, help="Application identity (required in snapshot mode)"
    )
    parser.add_argument(
        "--deployment", default=None, help="Deployment context identity (required in snapshot mode)"
    )
    parser.add_argument(
        "--workload", default=None, help="Workload identity (required in snapshot mode)"
    )
    parser.add_argument("--max-age-days", type=int, default=DEFAULT_MAX_AGE_DAYS)
    parser.add_argument(
        "--energy-qualified",
        action="store_true",
        default=None,
        help="Mark dynamic_joules as campaign-qualified",
    )
    parser.add_argument(
        "--held-out-pair", type=Path, help="Held-out MAZE diff report.json for fit validation"
    )
    parser.add_argument(
        "--held-out-runs",
        nargs="+",
        type=Path,
        help="Measured energy-test run dirs for the held-out revision pair",
    )
    parser.add_argument(
        "--previous-profile", type=Path, help="Previous calibration-profile.json for drift check"
    )
    parser.add_argument(
        "--diff-report",
        type=Path,
        help="MAZE diff report.json between previous and current calibration revisions",
    )
    parser.add_argument(
        "--diff-runs",
        nargs="+",
        type=Path,
        help="Measured energy-test runs between previous and current calibration revisions",
    )
    parser.add_argument(
        "--baseline-revision", default=None, help="Expected baseline 40-char SHA for drift check"
    )
    parser.add_argument(
        "--drift-candidate-revision",
        default=None,
        help="Expected candidate 40-char SHA for drift check (defaults to --revision)",
    )
    parser.add_argument("--drift-tolerance", type=float, default=DEFAULT_DRIFT_TOLERANCE_PERCENT)
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--markdown-summary",
        type=Path,
        help="Optional path to write a human-readable Markdown summary",
    )
    args = parser.parse_args()

    if args.n <= 0:
        parser.error("--n must be positive")
    n_high = args.n_high if args.n_high is not None else max(args.n, 10.0)
    if n_high < args.n:
        parser.error("--n-high must be >= --n")

    if args.revision is not None and not _SHA_RE.match(args.revision):
        parser.error("--revision must be a 40-character lowercase hex commit SHA")

    held_out = None
    if args.held_out_pair or args.held_out_runs:
        if not (args.held_out_pair and args.held_out_runs):
            parser.error("Held-out validation requires both --held-out-pair and --held-out-runs")
        held_out = (json.loads(args.held_out_pair.read_text()), args.held_out_runs)

    profiles_doc = json.loads(args.profiles.read_text()) if args.profiles is not None else None
    cli_route_inventory = _extract_route_inventory(profiles_doc=profiles_doc) or None

    drift = None
    if args.previous_profile or args.diff_report or args.diff_runs:
        if not (args.previous_profile and args.diff_report and args.diff_runs):
            parser.error(
                "Drift check requires --previous-profile, --diff-report and --diff-runs together"
            )
        primary_mix = json.loads(args.mix[0].read_text())
        curr_prov = {
            "application": args.application or "unknown",
            "deployment": args.deployment or "default",
            "workload": args.workload or "default",
        }
        drift = check_drift(
            json.loads(args.previous_profile.read_text()),
            json.loads(args.diff_report.read_text()),
            args.diff_runs,
            current_mix=primary_mix,
            current_provenance=curr_prov,
            baseline_revision=args.baseline_revision,
            current_revision=args.revision,
            drift_candidate_revision=args.drift_candidate_revision,
            route_inventory=cli_route_inventory,
            tolerance_percent=args.drift_tolerance,
        )

    if profiles_doc is not None:
        if args.pair or args.control or not args.runs or len(args.mix) != len(args.runs):
            parser.error(
                "Snapshot mode requires --profiles and matching counts of --mix and --runs (without --pair/--control)"
            )
        if not (args.revision and args.application and args.deployment and args.workload):
            parser.error(
                "Snapshot mode requires --revision (40-char SHA), --application, --deployment and --workload"
            )
        unchanged = [p for group in (args.unchanged or []) for p in group]
        mixes = [json.loads(m.read_text()) for m in args.mix]
        extra_cases = list(zip(mixes[1:], args.runs[1:])) or None
        result = calibrate_snapshot(
            profiles_doc,
            mixes[0],
            args.runs[0],
            extra_cases=extra_cases,
            unchanged_runs=unchanged or None,
            n=args.n,
            n_range=(args.n, n_high),
            calibration_revision=args.revision,
            application=args.application,
            deployment=args.deployment,
            workload=args.workload,
            max_age_days=args.max_age_days,
            drift=drift,
            held_out=held_out,
            held_out_tolerance=args.drift_tolerance,
            energy_qualified_override=args.energy_qualified,
        )
    else:
        if not (args.pair and args.control and args.unchanged) or not (
            len(args.pair) == len(args.mix) == len(args.control) == len(args.unchanged)
        ):
            parser.error(
                "Delta mode requires --pair, --mix, --control and --unchanged once per subject"
            )
        subjects = [
            (json.loads(p.read_text()), json.loads(m.read_text()), c, u)
            for p, m, c, u in zip(args.pair, args.mix, args.control, args.unchanged)
        ]
        result = calibrate(
            subjects,
            args.n,
            n_range=(args.n, n_high),
            calibration_revision=args.revision or "unknown",
            application=args.application or "unknown",
            deployment=args.deployment or "default",
            workload=args.workload or "default",
            max_age_days=args.max_age_days,
            drift=drift,
            held_out=held_out,
            held_out_tolerance=args.drift_tolerance,
            energy_qualified_override=args.energy_qualified,
        )

    text = json.dumps(result, indent=1) + "\n"
    if args.output:
        args.output.write_text(text)
    if args.markdown_summary:
        args.markdown_summary.parent.mkdir(parents=True, exist_ok=True)
        args.markdown_summary.write_text(format_markdown_summary(result))
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
