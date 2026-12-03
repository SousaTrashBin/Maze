"""Fit dynamic CPU package energy per leg to E_dyn ~ a*cycles + b*net_bytes + c*io_ops + d*io_bytes.

Each measured leg (pair-*/baseline|candidate with a meter, perf counts and a resource summary) is one
observation. The calibration kinds give each term its own variation; application legs alone move
them together, so their coefficients cannot be told apart. Bytes are counted once: transmit bytes
summed over containers. `--check` applies the fit to held-out legs without refitting.
"""

import argparse
import json
from pathlib import Path

from report import leg

# Cycles transferred better from stress-ng to Java. Joules per instruction varied with IPC.
TERMS = ("cycles", "net_bytes", "io_ops", "io_bytes")
OPTIONAL = ("instructions",)
UNITS = {
    "instructions": ("nJ per instruction", 1e9),
    "cycles": ("nJ per cycle", 1e9),
    "net_bytes": ("J per GB", 1e9),
    "io_ops": ("uJ per operation", 1e6),
    "io_bytes": ("J per GB", 1e9),
}


def observation(path):
    measured = leg(path)
    if measured["dynamic_joules"] is None or measured["cycles"] is None:
        raise ValueError(f"{path}: needs an energy meter and perf counts")
    services = json.loads((path / "resource-samples.summary.json").read_text())["services"].values()

    def total(*keys):
        values = [row[key] for row in services for key in keys]
        if any(value is None for value in values):
            raise ValueError(f"{path}: resource counters {keys} incomplete")
        return sum(values)

    return {
        "leg": str(path),
        "joules": measured["dynamic_joules"],
        "instructions": measured["instructions"],
        "cycles": measured["cycles"],
        "net_bytes": total("network_tx_bytes"),
        "io_ops": total("read_operations", "write_operations"),
        "io_bytes": total("read_bytes", "write_bytes"),
    }


def observations(roots):
    return [
        observation(side)
        for root in roots
        for side in sorted(Path(root).glob("pair-*/*"))
        if side.name in ("baseline", "candidate")
    ]


def solve(rows, terms):
    """Least squares without intercept, via column-scaled normal equations."""
    for term in terms:
        if any(row.get(term) is None for row in rows):
            raise ValueError(f"{term} is missing from one or more legs")
    scale = [max(abs(row[t]) for row in rows) or 1 for t in terms]
    x = [[row[t] / s for t, s in zip(terms, scale)] for row in rows]
    n = len(terms)
    a = [
        [sum(r[i] * r[j] for r in x) for j in range(n)]
        + [sum(r[i] * row["joules"] for r, row in zip(x, rows))]
        for i in range(n)
    ]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[pivot][col]) < 1e-9 * len(rows):
            raise ValueError(
                f"{terms[col]} has no independent variation; add calibration legs that move it"
            )
        a[col], a[pivot] = a[pivot], a[col]
        for r in range(n):
            if r != col:
                f = a[r][col] / a[col][col]
                a[r] = [v - f * w for v, w in zip(a[r], a[col])]
    return {t: a[i][n] / a[i][i] / s for i, (t, s) in enumerate(zip(terms, scale))}


def predict(model, row):
    return sum(model[t] * row[t] for t in model)


def residuals(model, rows, disk_joules_per_gb=None):
    result = [
        {
            "leg": row["leg"],
            "measured_joules": row["joules"],
            "predicted_joules": predict(model, row),
            "error_percent": 100 * (predict(model, row) / row["joules"] - 1)
            if row["joules"] > 0
            else None,
        }
        for row in rows
    ]
    if disk_joules_per_gb is not None:
        # Outside the meter: a literature coefficient times block bytes, never mixed into measured joules.
        for entry, row in zip(result, rows):
            entry["estimated_disk_device_joules"] = disk_joules_per_gb * row["io_bytes"] / 1e9
    return result


def fit(rows, terms=TERMS, disk_joules_per_gb=None):
    if len(rows) < len(terms) + 2:
        raise ValueError(f"Need at least {len(terms) + 2} legs for {len(terms)} terms")
    model = solve(rows, terms)
    mean = sum(row["joules"] for row in rows) / len(rows)
    sse = sum((row["joules"] - predict(model, row)) ** 2 for row in rows)
    sst = sum((row["joules"] - mean) ** 2 for row in rows)
    return {
        "legs": len(rows),
        "coefficients": model,
        "readable": {t: {"value": v * UNITS[t][1], "unit": UNITS[t][0]} for t, v in model.items()},
        "r_squared": 1 - sse / sst if sst else None,
        # A negative cost means the term absorbs another's error; do not use it for estimates.
        "negative_terms": [t for t, v in model.items() if v < 0],
        "residuals": residuals(model, rows, disk_joules_per_gb),
        "disk_device_joules_per_gb": disk_joules_per_gb,
        "disk_device_scope": None
        if disk_joules_per_gb is None
        else "estimated from the given coefficient; not measured, not part of measured or predicted joules",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", nargs="+", type=Path, help="Evidence roots used for the fit")
    parser.add_argument("--terms", default=",".join(TERMS))
    parser.add_argument("--check", nargs="*", type=Path, default=[], help="Held-out evidence roots")
    parser.add_argument(
        "--disk-device-joules-per-gb",
        type=float,
        help="Literature coefficient for the storage device's own energy, reported separately",
    )
    args = parser.parse_args()
    terms = tuple(args.terms.split(","))
    if not set(terms) <= set(TERMS + OPTIONAL):
        parser.error(f"terms must come from {TERMS + OPTIONAL}")
    disk = args.disk_device_joules_per_gb
    if disk is not None and disk < 0:
        parser.error("the disk coefficient must be non-negative")
    result = fit(observations(args.evidence), terms, disk)
    if args.check:
        result["check"] = residuals(result["coefficients"], observations(args.check), disk)
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
