"""Calibrated relative energy & CPU impact assessment over static MAZE work deltas.

Consumes a Schema v1 ``calibration-profile.json`` and projects MAZE's symbolic work polynomials
into workload-weighted relative percentage changes, ranked by service/database impact and
guarded by noise bands, held-out validation, and coverage gaps. PR reports use relative estimates.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from typing import Any

from orchestrator.core.communication.operation_flow import path_matches, path_specificity
from orchestrator.core.energy.profile import Count, Demand, OperationProfile, minus, render, rises

type Poly = dict[int, float]


def demand_deltas(before: Demand, after: Demand) -> dict[str, Counter[int]]:
    """Per-counter polynomial work change between baseline and candidate Demand."""
    deltas = {
        f"requests {label}": minus(
            after.requests.get(label, Counter()), before.requests.get(label, Counter())
        )
        for label in sorted(before.requests.keys() | after.requests.keys())
    }
    deltas["data accesses"] = minus(after.data_accesses, before.data_accesses)
    deltas["statements"] = minus(after.work, before.work)
    return {name: delta for name, delta in deltas.items() if delta}


def max_loop_degree(count: Count) -> int:
    """Highest polynomial power of ``n`` present in ``count`` (0 when constant/empty)."""
    return max((degree for degree, coeff in count.items() if coeff), default=0)


def poly_eval(poly: Poly, n: float) -> float:
    return sum(coeff * (n**degree) for degree, coeff in poly.items())


def poly_add(left: Poly, right: Poly) -> Poly:
    merged: Poly = {}
    for degree in left.keys() | right.keys():
        coeff = left.get(degree, 0.0) + right.get(degree, 0.0)
        if abs(coeff) >= 1e-15:
            merged[degree] = coeff
    return merged


def poly_scale(count: Count, factor: float) -> Poly:
    if abs(factor) < 1e-15:
        return {}
    return {
        degree: float(coeff) * factor
        for degree, coeff in count.items()
        if coeff and abs(float(coeff) * factor) >= 1e-15
    }


def poly_derivative(poly: Poly) -> Poly:
    return {
        degree - 1: degree * coeff
        for degree, coeff in poly.items()
        if degree >= 1 and abs(degree * coeff) >= 1e-15
    }


def poly_real_roots(poly: Poly, low: float, high: float) -> list[float]:
    """Find real roots of ``poly`` strictly inside ``(low, high)`` via Rolle's theorem."""
    scale = max((abs(c) for c in poly.values()), default=0.0)
    if high <= low or scale < 1e-15:
        return []
    norm = {d: c / scale for d, c in poly.items() if abs(c) / scale >= 1e-15}
    degree = max(norm.keys(), default=0)
    if degree <= 0:
        return []
    if degree == 1:
        c1 = norm.get(1, 0.0)
        c0 = norm.get(0, 0.0)
        if abs(c1) < 1e-15:
            return []
        root = -c0 / c1
        return [root] if low < root < high else []
    critical = poly_real_roots(poly_derivative(norm), low, high)
    boundaries = [low, *critical, high]
    roots: list[float] = []
    for left, right in pairwise(boundaries):
        if right <= left:
            continue
        f_left = poly_eval(norm, left)
        f_right = poly_eval(norm, right)
        if abs(f_left) <= 1e-14:
            if left > low:
                roots.append(left)
            continue
        if f_left * f_right < 0.0:
            lo, hi = left, right
            f_lo = f_left
            for _ in range(64):
                mid = 0.5 * (lo + hi)
                f_mid = poly_eval(norm, mid)
                if abs(f_mid) <= 1e-15:
                    lo = hi = mid
                    break
                if f_lo * f_mid <= 0.0:
                    hi = mid
                else:
                    lo, f_lo = mid, f_mid
            roots.append(0.5 * (lo + hi))
    return roots


def poly_extrema(poly: Poly, low: float, high: float) -> tuple[float, float]:
    """Exact minimum and maximum of ``poly`` over the closed interval ``[low, high]``."""
    degree = max(poly.keys(), default=0)
    if degree == 0:
        val = poly.get(0, 0.0)
        return val, val
    if high <= low:
        val = poly_eval(poly, low)
        return val, val
    interior = poly_real_roots(poly_derivative(poly), low, high)
    samples = [poly_eval(poly, x) for x in (low, *interior, high)]
    return min(samples), max(samples)


def serialize_profiles(profiles: Mapping[tuple[str, str, str], OperationProfile]) -> dict[str, Any]:
    """Serialize OperationProfile objects into Schema v1 JSON for snapshot calibration."""
    rows: list[dict[str, Any]] = []
    for profile in sorted(profiles.values(), key=lambda item: item.entry):
        demand_doc: dict[str, Any] = {}
        for service in sorted(profile.demand):
            demand = profile.demand[service]
            entry: dict[str, Any] = {}
            if demand.requests:
                entry["requests"] = {
                    label: render(count) for label, count in sorted(demand.requests.items())
                }
            if demand.data_accesses:
                entry["data_accesses"] = render(demand.data_accesses)
            if demand.work:
                entry["statements"] = render(demand.work)
            if entry:
                demand_doc[service] = entry
        rows.append(
            {
                "service": profile.service,
                "method": profile.method,
                "path": profile.path,
                "file": profile.file,
                "line": profile.line,
                "coverage_gaps": len(profile.coverage),
                "demand": demand_doc,
            }
        )
    return {"schema_version": 1, "profiles": rows}


@dataclass(frozen=True, slots=True)
class UnitCosts:
    requests: float
    data_accesses: float
    statements: float
    database: float

    def cost_poly(
        self,
        requests: Count,
        data_accesses: Count,
        statements: Count,
        database: Count,
        scale: float,
    ) -> Poly:
        total: Poly = {}
        for count, weight in (
            (requests, self.requests),
            (data_accesses, self.data_accesses),
            (statements, self.statements),
            (database, self.database),
        ):
            if count and weight:
                total = poly_add(total, poly_scale(count, scale * weight))
        return total


@dataclass(frozen=True, slots=True)
class ServiceBaseline:
    dynamic_cpu_seconds: float
    dynamic_joules: float | None = None
    noise_band_percent: float | None = None


@dataclass(frozen=True, slots=True)
class WorkloadMix:
    requests: Mapping[str, int]
    databases: Mapping[str, tuple[str, ...] | str]


@dataclass(frozen=True, slots=True)
class DriftStatus:
    status: str
    recalibration_needed: bool
    predicted_cpu_change_percent: float | None = None
    measured_cpu_change_percent: float | None = None
    predicted_energy_change_percent: float | None = None
    measured_energy_change_percent: float | None = None
    tolerance_percent: float = 15.0
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class Provenance:
    application: str = "unknown"
    deployment: str = "default"
    workload: str = "default"
    workload_mix_sha256: str = ""
    source_revision: str = "unknown"


@dataclass(frozen=True, slots=True)
class CalibrationProfile:
    schema_version: int
    created_at: datetime
    max_age_days: int
    calibration_revision: str
    meter: str
    metric_basis: str
    scope: str
    energy_attribution_basis: str | None
    n: float
    n_range: tuple[float, float]
    cpu_costs: UnitCosts
    energy_costs: UnitCosts | None
    joules_per_cpu_second: float | None
    workload_mix: WorkloadMix
    total_dynamic_cpu_seconds: float | None
    total_dynamic_joules: float | None
    services: Mapping[str, ServiceBaseline]
    fit_mode: str
    energy_qualified: bool
    held_out_validated: bool
    drift: DriftStatus
    provenance: Provenance


@dataclass(frozen=True, slots=True)
class ServiceImpact:
    service: str
    role: str
    status: str
    severity: str
    loop_amplified: bool
    coverage_gaps: int
    noise_band_percent: float | None
    cpu_change_percent_range: tuple[float, float] | None
    energy_change_percent_range: tuple[float, float] | None
    structural_deltas: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class EndpointAssessment:
    entry_service: str
    method: str
    path: str
    status: str
    severity: str
    loop_amplified: bool
    coverage_gaps: int
    mix_requests: int
    estimated_cpu_change_percent_range: tuple[float, float] | None
    estimated_energy_change_percent_range: tuple[float, float] | None
    affected_services: tuple[str, ...]
    reason: str


def _range_dict(values: tuple[float, float] | None) -> dict[str, float] | None:
    if values is None:
        return None
    return {"min": round(values[0], 3), "max": round(values[1], 3)}


@dataclass(frozen=True, slots=True)
class EnergyAssessment:
    profile_revision: str
    application: str
    deployment: str
    workload: str
    created_at: str
    age_days: float
    max_age_days: int
    stale: bool
    recalibration_needed: bool
    suppression_allowed: bool
    held_out_validated: bool
    drift_status: str
    drift_reason: str | None
    meter: str
    metric_basis: str
    scope: str
    energy_attribution_basis: str | None
    energy_qualified: bool
    n: float
    n_range: tuple[float, float]
    overall_cpu_change_percent_range: tuple[float, float] | None
    overall_energy_change_percent_range: tuple[float, float] | None
    partial_assessment: bool
    unmatched_mix_requests: int
    added_endpoints: int
    removed_endpoints: int
    services: tuple[ServiceImpact, ...]
    endpoints: tuple[EndpointAssessment, ...]
    key_statuses: Mapping[tuple[str, str, str, str], tuple[str, str]]
    status_counts: Mapping[str, int]
    loop_amplified_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "profile": {
                "calibration_revision": self.profile_revision,
                "application": self.application,
                "deployment": self.deployment,
                "workload": self.workload,
                "created_at": self.created_at,
                "age_days": round(self.age_days, 2),
                "max_age_days": self.max_age_days,
                "stale": self.stale,
                "recalibration_needed": self.recalibration_needed,
                "suppression_allowed": self.suppression_allowed,
                "held_out_validated": self.held_out_validated,
                "drift_status": self.drift_status,
                "drift_reason": self.drift_reason,
                "meter": self.meter,
                "metric_basis": self.metric_basis,
                "scope": self.scope,
                "energy_attribution_basis": self.energy_attribution_basis,
                "energy_qualified": self.energy_qualified,
                "n": self.n,
                "n_range": [self.n_range[0], self.n_range[1]],
            },
            "overall": {
                "scope": "covered_traffic_only",
                "partial_assessment": self.partial_assessment,
                "unmatched_mix_requests": self.unmatched_mix_requests,
                "added_endpoints": self.added_endpoints,
                "removed_endpoints": self.removed_endpoints,
                "unassessed_endpoints": self.added_endpoints + self.removed_endpoints,
                "estimated_cpu_change_percent_range": _range_dict(
                    self.overall_cpu_change_percent_range
                ),
                "estimated_energy_change_percent_range": _range_dict(
                    self.overall_energy_change_percent_range
                ),
                "status_counts": dict(self.status_counts),
                "loop_amplified_findings": self.loop_amplified_count,
            },
            "services": [
                {
                    "service": item.service,
                    "role": item.role,
                    "status": item.status,
                    "severity": item.severity,
                    "loop_amplified": item.loop_amplified,
                    "coverage_gaps": item.coverage_gaps,
                    "noise_band_percent": item.noise_band_percent,
                    "estimated_cpu_change_percent_range": _range_dict(
                        item.cpu_change_percent_range
                    ),
                    "estimated_energy_change_percent_range": _range_dict(
                        item.energy_change_percent_range
                    ),
                    "structural_deltas": dict(item.structural_deltas),
                }
                for item in self.services
            ],
            "endpoints": [
                {
                    "entry_service": item.entry_service,
                    "method": item.method,
                    "path": item.path,
                    "status": item.status,
                    "severity": item.severity,
                    "loop_amplified": item.loop_amplified,
                    "coverage_gaps": item.coverage_gaps,
                    "mix_requests": item.mix_requests,
                    "estimated_cpu_change_percent_range": _range_dict(
                        item.estimated_cpu_change_percent_range
                    ),
                    "estimated_energy_change_percent_range": _range_dict(
                        item.estimated_energy_change_percent_range
                    ),
                    "affected_services": list(item.affected_services),
                    "reason": item.reason,
                }
                for item in self.endpoints
            ],
        }


def _finite_float(value: Any, name: str, *, non_negative: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Calibration {name} must be a number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"Calibration {name} must be finite")
    if non_negative and result < 0:
        raise ValueError(f"Calibration {name} must be non-negative")
    return result


def _parse_unit_costs(raw: Any, label: str) -> UnitCosts:
    if not isinstance(raw, Mapping):
        raise ValueError(f"Calibration {label} must be an object")
    keys = ("requests", "data_accesses", "statements", "database")
    values: dict[str, float] = {}
    for key in keys:
        if key not in raw:
            raise ValueError(f"Calibration {label} missing {key}")
        values[key] = _finite_float(raw[key], f"{label}.{key}", non_negative=True)
    if all(v == 0.0 for v in values.values()):
        raise ValueError(f"Calibration {label} has all-zero unit costs")
    return UnitCosts(
        requests=values["requests"],
        data_accesses=values["data_accesses"],
        statements=values["statements"],
        database=values["database"],
    )


def _parse_datetime(value: Any) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError("Calibration created_at must be an ISO-8601 string")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def load_calibration_profile(path: Path) -> CalibrationProfile:
    """Load and fail-closed validate a Schema v1 calibration-profile.json file."""
    try:
        raw = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise ValueError("Calibration profile must be valid JSON") from exc
    if not isinstance(raw, Mapping):
        raise ValueError("Calibration profile must be a JSON object")
    if raw.get("schema_version") != 1 or isinstance(raw.get("schema_version"), bool):
        raise ValueError("Unsupported calibration profile schema_version")
    created_at = _parse_datetime(raw.get("created_at"))
    max_age_days = raw.get("max_age_days")
    if type(max_age_days) is not int or max_age_days <= 0:
        raise ValueError("Calibration max_age_days must be a positive integer")
    revision = raw.get("calibration_revision")
    if not isinstance(revision, str) or not revision:
        raise ValueError("Calibration calibration_revision must be a non-empty string")
    host = raw.get("host")
    if not isinstance(host, Mapping):
        raise ValueError("Calibration host must be an object")
    for key in ("meter", "metric_basis", "scope"):
        if not isinstance(host.get(key), str) or not host[key]:
            raise ValueError(f"Calibration host.{key} must be a non-empty string")

    n_val = _finite_float(raw.get("n"), "n", non_negative=True)
    if n_val <= 0:
        raise ValueError("Calibration n must be positive")
    n_range_raw = raw.get("n_range")
    if not isinstance(n_range_raw, list) or len(n_range_raw) != 2:
        raise ValueError("Calibration n_range must be a 2-element list")
    low = _finite_float(n_range_raw[0], "n_range[0]", non_negative=True)
    high = _finite_float(n_range_raw[1], "n_range[1]", non_negative=True)
    if low <= 0 or high < low:
        raise ValueError("Calibration n_range must satisfy 0 < min <= max")

    unit_costs_raw = raw.get("unit_costs")
    if not isinstance(unit_costs_raw, Mapping):
        raise ValueError("Calibration unit_costs must be an object")
    cpu_costs = _parse_unit_costs(unit_costs_raw.get("cpu_seconds"), "unit_costs.cpu_seconds")
    dyn_raw = unit_costs_raw.get("dynamic_joules")
    energy_costs = (
        None if dyn_raw is None else _parse_unit_costs(dyn_raw, "unit_costs.dynamic_joules")
    )
    attr_basis = host.get("energy_attribution_basis")
    if attr_basis is not None and not isinstance(attr_basis, str):
        raise ValueError("Calibration host.energy_attribution_basis must be a string or null")
    if attr_basis is None and energy_costs is not None:
        attr_basis = "hardware_domain_attribution"
    j_per_cpu = (
        None
        if raw.get("joules_per_cpu_second") is None
        else _finite_float(
            raw.get("joules_per_cpu_second"), "joules_per_cpu_second", non_negative=True
        )
    )

    mix_raw = raw.get("workload_mix")
    if not isinstance(mix_raw, Mapping) or not isinstance(mix_raw.get("requests"), Mapping):
        raise ValueError("Calibration workload_mix.requests must be an object")
    requests: dict[str, int] = {}
    for key, count in mix_raw["requests"].items():
        if not isinstance(key, str) or len(key.split(" ")) not in (2, 3):
            raise ValueError("Calibration workload_mix contains an invalid request key")
        if type(count) is not int or count < 0:
            raise ValueError("Calibration workload_mix contains an invalid request count")
        requests[key] = count
    databases_raw = mix_raw.get("databases") or {}
    if not isinstance(databases_raw, Mapping):
        raise ValueError("Calibration workload_mix.databases must be an object")
    databases: dict[str, tuple[str, ...] | str] = {}
    for db, users in databases_raw.items():
        if not isinstance(db, str) or not db:
            raise ValueError("Invalid database name in workload_mix.databases")
        if users == "*":
            databases[db] = "*"
        elif isinstance(users, list) and all(isinstance(u, str) and u for u in users):
            databases[db] = tuple(users)
        else:
            raise ValueError(f"Invalid database users for {db!r}")

    baselines_raw = raw.get("baselines")
    if not isinstance(baselines_raw, Mapping) or not isinstance(
        baselines_raw.get("services"), Mapping
    ):
        raise ValueError("Calibration baselines.services must be an object")
    total_cpu = (
        None
        if baselines_raw.get("total_dynamic_cpu_seconds") is None
        else _finite_float(
            baselines_raw.get("total_dynamic_cpu_seconds"), "baselines.total_dynamic_cpu_seconds"
        )
    )
    total_joules = (
        None
        if baselines_raw.get("total_dynamic_joules") is None
        else _finite_float(
            baselines_raw.get("total_dynamic_joules"), "baselines.total_dynamic_joules"
        )
    )
    services: dict[str, ServiceBaseline] = {}
    for svc, row in baselines_raw["services"].items():
        if not isinstance(svc, str) or not isinstance(row, Mapping):
            raise ValueError("Calibration contains an invalid service baseline entry")
        dyn_cpu = _finite_float(
            row.get("dynamic_cpu_seconds"), f"baselines.services.{svc}.dynamic_cpu_seconds"
        )
        dyn_j = (
            None
            if row.get("dynamic_joules") is None
            else _finite_float(
                row.get("dynamic_joules"), f"baselines.services.{svc}.dynamic_joules"
            )
        )
        noise = (
            None
            if row.get("noise_band_percent") is None
            else _finite_float(
                row.get("noise_band_percent"),
                f"baselines.services.{svc}.noise_band_percent",
                non_negative=True,
            )
        )
        services[svc] = ServiceBaseline(dyn_cpu, dyn_j, noise)

    quality_raw = raw.get("quality")
    if not isinstance(quality_raw, Mapping) or not isinstance(quality_raw.get("fit_mode"), str):
        raise ValueError("Calibration quality.fit_mode must be a string")
    if type(quality_raw.get("energy_qualified")) is not bool:
        raise ValueError("Calibration quality.energy_qualified must be a boolean")
    if "points" in quality_raw:
        pts = quality_raw["points"]
        if type(pts) is not int or pts <= 0:
            raise ValueError("Calibration quality.points must be a positive integer")
    held_out_validated = quality_raw.get("held_out_validated", False)
    if type(held_out_validated) is not bool:
        raise ValueError("Calibration quality.held_out_validated must be a boolean")

    drift_raw = raw.get("drift")
    if not isinstance(drift_raw, Mapping) or drift_raw.get("status") not in (
        "ok",
        "drift_detected",
        "unchecked",
        "incompatible",
    ):
        raise ValueError(
            "Calibration drift.status must be ok, drift_detected, incompatible or unchecked"
        )
    if type(drift_raw.get("recalibration_needed")) is not bool:
        raise ValueError("Calibration drift.recalibration_needed must be a boolean")
    drift_reason = drift_raw.get("reason")
    if drift_reason is not None and not isinstance(drift_reason, str):
        raise ValueError("Calibration drift.reason must be a string or null")

    def opt_float(field: str, *, non_negative: bool = False) -> float | None:
        val = drift_raw.get(field)
        return (
            None if val is None else _finite_float(val, f"drift.{field}", non_negative=non_negative)
        )

    drift = DriftStatus(
        status=drift_raw["status"],
        recalibration_needed=drift_raw["recalibration_needed"]
        or drift_raw["status"] == "incompatible",
        predicted_cpu_change_percent=opt_float("predicted_cpu_change_percent"),
        measured_cpu_change_percent=opt_float("measured_cpu_change_percent"),
        predicted_energy_change_percent=opt_float("predicted_energy_change_percent"),
        measured_energy_change_percent=opt_float("measured_energy_change_percent"),
        tolerance_percent=opt_float("tolerance_percent", non_negative=True) or 15.0,
        reason=drift_reason,
    )

    prov_raw = raw.get("provenance") or {}
    if not isinstance(prov_raw, Mapping):
        raise ValueError("Calibration provenance must be an object")
    provenance = Provenance(
        application=str(prov_raw.get("application", "unknown")),
        deployment=str(prov_raw.get("deployment", "default")),
        workload=str(prov_raw.get("workload", "default")),
        workload_mix_sha256=str(prov_raw.get("workload_mix_sha256", "")),
        source_revision=str(prov_raw.get("source_revision", revision)),
    )

    return CalibrationProfile(
        schema_version=1,
        created_at=created_at,
        max_age_days=max_age_days,
        calibration_revision=revision,
        meter=host["meter"],
        metric_basis=host["metric_basis"],
        scope=host["scope"],
        energy_attribution_basis=attr_basis,
        n=n_val,
        n_range=(low, high),
        cpu_costs=cpu_costs,
        energy_costs=energy_costs,
        joules_per_cpu_second=j_per_cpu,
        workload_mix=WorkloadMix(requests=requests, databases=databases),
        total_dynamic_cpu_seconds=total_cpu,
        total_dynamic_joules=total_joules,
        services=services,
        fit_mode=quality_raw["fit_mode"],
        energy_qualified=quality_raw["energy_qualified"],
        held_out_validated=held_out_validated,
        drift=drift,
        provenance=provenance,
    )


def resolve_mix_counts(
    mix: WorkloadMix, entries: set[tuple[str, str, str]]
) -> tuple[dict[tuple[str, str, str], int], list[str]]:
    """Resolve each workload-mix request to at most one canonical endpoint by specificity."""
    unique_entries = sorted(entries)
    counts: dict[tuple[str, str, str], int] = {}
    unmatched: list[str] = []
    for key, count in mix.requests.items():
        parts = key.split(" ")
        if len(parts) == 2:
            owner_filter: str | None = None
            method, path = parts
        else:
            owner_filter, method, path = parts
        matches = [
            (entry_svc, verb, route)
            for entry_svc, verb, route in unique_entries
            if (owner_filter is None or entry_svc == owner_filter)
            and (verb == method or verb == "ANY")
            and path_matches(path, route)
        ]
        if not matches:
            unmatched.append(key)
            continue

        scored = [
            ((0 if verb == method else 1, path_specificity(path, route)), (entry_svc, verb, route))
            for entry_svc, verb, route in matches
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


def check_profile_compatibility(
    before: Mapping[tuple[str, str, str], OperationProfile],
    after: Mapping[tuple[str, str, str], OperationProfile],
    model_services: tuple[str, ...],
    profile: CalibrationProfile,
) -> str | None:
    """Return a diagnostic if the profile shares no services or routes with the analyzed app."""
    app_services = set(model_services) | {e[0] for e in before.keys() | after.keys()}
    if app_services & profile.services.keys():
        return None
    all_entries = set(before.keys()) | set(after.keys())
    counts, _ = resolve_mix_counts(profile.workload_mix, all_entries)
    if not counts:
        return (
            f"Calibration profile ({profile.provenance.application}/{profile.provenance.deployment}) "
            "matches no services or endpoints in this application; falling back to structural diff."
        )
    return None


def _pct_range(
    delta_pair: tuple[float, float] | None, baseline: float | None
) -> tuple[float, float] | None:
    if delta_pair is None or baseline is None or baseline <= 0:
        return None
    p0 = 100.0 * delta_pair[0] / baseline
    p1 = 100.0 * delta_pair[1] / baseline
    return (min(p0, p1), max(p0, p1))


def _max_abs(pair: tuple[float, float] | None) -> float:
    return 0.0 if pair is None else max(abs(pair[0]), abs(pair[1]))


def _classify_cpu(
    *,
    in_mix: bool,
    gaps: int,
    has_baseline: bool,
    zero_unit_cost: bool,
    any_rises: bool,
    loop_amplified: bool,
    suppression_allowed: bool,
    noise_band: float | None,
    cpu_pct: tuple[float, float] | None,
) -> tuple[str, str]:
    """Classify impact purely on CPU metrics; energy never gates noise suppression."""
    if gaps > 0:
        severity = "high" if loop_amplified else ("medium" if any_rises else "info")
        return "incomplete", severity
    if not in_mix or not has_baseline or zero_unit_cost:
        severity = "high" if loop_amplified else ("medium" if any_rises else "info")
        return "uncalibrated", severity
    if loop_amplified and (any_rises or (cpu_pct is not None and cpu_pct[1] > 0)):
        return "calibrated", "high"
    if suppression_allowed and noise_band is not None and _max_abs(cpu_pct) <= noise_band:
        return "within_noise", "info"
    if cpu_pct is None:
        return "calibrated", "medium" if any_rises else "info"
    increase = cpu_pct[1]
    if increase <= 0:
        return "calibrated", "info"
    if increase >= 10.0 or (
        noise_band is not None and noise_band > 0 and increase >= 2.0 * noise_band
    ):
        return "calibrated", "high"
    return "calibrated", "medium"


_STATUS_PRIORITY = {"incomplete": 0, "uncalibrated": 1, "calibrated": 2, "within_noise": 3}
_SEVERITY_PRIORITY = {"high": 0, "medium": 1, "info": 2}


def _combine_status(pairs: list[tuple[str, str]]) -> tuple[str, str]:
    worst_status = min((s for s, _ in pairs), key=_STATUS_PRIORITY.__getitem__)
    worst_severity = min((sev for _, sev in pairs), key=_SEVERITY_PRIORITY.__getitem__)
    return worst_status, worst_severity


def _combine_deltas(items: list[Count]) -> Count:
    total: Count = Counter()
    for item in items:
        total.update(item)
    return Counter({d: c for d, c in total.items() if c})


def assess_energy_deltas(
    before: Mapping[tuple[str, str, str], OperationProfile],
    after: Mapping[tuple[str, str, str], OperationProfile],
    profile: CalibrationProfile,
    *,
    now: datetime | None = None,
) -> EnergyAssessment:
    """Assess static operation deltas against calibrated unit costs, traffic mix, and noise bands."""
    all_entries = set(before.keys()) | set(after.keys())
    common_entries = set(before.keys()) & set(after.keys())
    added_entries = sorted(set(after.keys()) - set(before.keys()))
    removed_entries = sorted(set(before.keys()) - set(after.keys()))
    resolved_counts, unmatched = resolve_mix_counts(profile.workload_mix, all_entries)
    unmatched_mix_requests = sum(profile.workload_mix.requests[key] for key in unmatched)
    low_n, high_n = profile.n_range

    reference_now = now or datetime.now(UTC)
    age_days = max(0.0, (reference_now - profile.created_at).total_seconds() / 86400.0)
    stale = age_days > profile.max_age_days
    suppression_allowed = (
        profile.held_out_validated and not stale and not profile.drift.recalibration_needed
    )

    key_statuses: dict[tuple[str, str, str, str], tuple[str, str]] = {}
    endpoint_rows: list[EndpointAssessment] = []

    svc_role: dict[str, str] = {}
    svc_deltas: dict[str, list[dict[str, Count]]] = {}
    svc_loop: dict[str, bool] = {}
    svc_gaps: dict[str, int] = {}
    svc_in_mix: dict[str, bool] = {}
    svc_zero_cost: dict[str, bool] = {}
    svc_energy_zero_cost: dict[str, bool] = {}
    svc_cpu_poly: dict[str, Poly] = {}
    svc_energy_poly: dict[str, Poly] = {}

    overall_cpu_poly: Poly = {}
    overall_energy_poly: Poly = {}
    has_overall_cpu_mix = False
    has_overall_energy_mix = False
    loop_amplified_count = 0

    for entry in sorted(common_entries):
        entry_service, method, path = entry
        old, new = before[entry], after[entry]
        gaps = len({*old.coverage, *new.coverage})
        changed_services: list[tuple[str, dict[str, Count]]] = []
        for service in sorted(old.demand.keys() | new.demand.keys()):
            deltas = demand_deltas(
                old.demand.get(service, Demand()), new.demand.get(service, Demand())
            )
            if deltas:
                changed_services.append((service, deltas))
        if not changed_services:
            continue

        mix_requests = resolved_counts.get(entry, 0)
        in_mix = mix_requests > 0

        ep_cpu_poly: Poly = {}
        ep_energy_poly: Poly = {}
        ep_loop = False
        ep_affected: list[str] = []
        ep_missing_baseline = False
        ep_zero_cost = False
        ep_energy_zero_cost = False
        ep_statuses: list[tuple[str, str]] = []

        for service, deltas in changed_services:
            ep_affected.append(service)
            svc_role.setdefault(service, "application")
            svc_deltas.setdefault(service, []).append(deltas)
            svc_gaps[service] = svc_gaps.get(service, 0) + gaps
            svc_in_mix[service] = svc_in_mix.get(service, False) or in_mix

            req_delta = _combine_deltas([d for k, d in deltas.items() if k.startswith("requests ")])
            da_delta = deltas.get("data accesses", Counter())
            st_delta = deltas.get("statements", Counter())

            service_rises = any(rises(d) for d in deltas.values())
            service_loop = any(rises(d) and max_loop_degree(d) >= 1 for d in deltas.values())
            if service_loop:
                loop_amplified_count += 1
            ep_loop = ep_loop or service_loop
            svc_loop[service] = svc_loop.get(service, False) or service_loop

            app_zero_cost = (
                (bool(req_delta) and profile.cpu_costs.requests <= 0.0)
                or (bool(da_delta) and profile.cpu_costs.data_accesses <= 0.0)
                or (bool(st_delta) and profile.cpu_costs.statements <= 0.0)
            )
            if app_zero_cost:
                svc_zero_cost[service] = True
                ep_zero_cost = True
            app_energy_zero_cost = profile.energy_costs is not None and (
                (bool(req_delta) and profile.energy_costs.requests <= 0.0)
                or (bool(da_delta) and profile.energy_costs.data_accesses <= 0.0)
                or (bool(st_delta) and profile.energy_costs.statements <= 0.0)
            )
            if app_energy_zero_cost:
                svc_energy_zero_cost[service] = True
                ep_energy_zero_cost = True

            baseline = profile.services.get(service)
            service_has_baseline = baseline is not None and baseline.dynamic_cpu_seconds > 0
            if in_mix and not service_has_baseline:
                ep_missing_baseline = True

            app_cpu_pct: tuple[float, float] | None = None
            if in_mix:
                if not app_zero_cost:
                    c_poly = profile.cpu_costs.cost_poly(
                        req_delta, da_delta, st_delta, Counter(), float(mix_requests)
                    )
                    svc_cpu_poly[service] = poly_add(svc_cpu_poly.get(service, {}), c_poly)
                    ep_cpu_poly = poly_add(ep_cpu_poly, c_poly)
                    if baseline is not None:
                        app_cpu_pct = _pct_range(
                            poly_extrema(c_poly, low_n, high_n), baseline.dynamic_cpu_seconds
                        )
                if profile.energy_costs is not None and not app_energy_zero_cost:
                    e_poly = profile.energy_costs.cost_poly(
                        req_delta, da_delta, st_delta, Counter(), float(mix_requests)
                    )
                    svc_energy_poly[service] = poly_add(svc_energy_poly.get(service, {}), e_poly)
                    ep_energy_poly = poly_add(ep_energy_poly, e_poly)

            app_pair = _classify_cpu(
                in_mix=in_mix,
                gaps=gaps,
                has_baseline=service_has_baseline,
                zero_unit_cost=app_zero_cost,
                any_rises=service_rises,
                loop_amplified=service_loop,
                suppression_allowed=suppression_allowed,
                noise_band=baseline.noise_band_percent if baseline is not None else None,
                cpu_pct=app_cpu_pct,
            )
            finding_pairs = [app_pair]

            if da_delta:
                da_rises = rises(da_delta)
                da_loop = da_rises and max_loop_degree(da_delta) >= 1
                db_zero_cost = profile.cpu_costs.database <= 0.0
                db_energy_zero_cost = (
                    profile.energy_costs is not None and profile.energy_costs.database <= 0.0
                )
                for db_name, users in profile.workload_mix.databases.items():
                    if users != "*" and service not in users:
                        continue
                    ep_affected.append(db_name)
                    svc_role[db_name] = "database"
                    svc_deltas.setdefault(db_name, []).append({"database accesses": da_delta})
                    svc_gaps[db_name] = svc_gaps.get(db_name, 0) + gaps
                    svc_in_mix[db_name] = svc_in_mix.get(db_name, False) or in_mix
                    svc_loop[db_name] = svc_loop.get(db_name, False) or da_loop
                    if db_zero_cost:
                        svc_zero_cost[db_name] = True
                        ep_zero_cost = True
                    if db_energy_zero_cost:
                        svc_energy_zero_cost[db_name] = True
                        ep_energy_zero_cost = True
                    db_base = profile.services.get(db_name)
                    db_has_base = db_base is not None and db_base.dynamic_cpu_seconds > 0
                    if in_mix and not db_has_base:
                        ep_missing_baseline = True
                    db_cpu_pct: tuple[float, float] | None = None
                    if in_mix:
                        if not db_zero_cost:
                            dc_poly = profile.cpu_costs.cost_poly(
                                Counter(), Counter(), Counter(), da_delta, float(mix_requests)
                            )
                            svc_cpu_poly[db_name] = poly_add(svc_cpu_poly.get(db_name, {}), dc_poly)
                            ep_cpu_poly = poly_add(ep_cpu_poly, dc_poly)
                            if db_base is not None:
                                db_cpu_pct = _pct_range(
                                    poly_extrema(dc_poly, low_n, high_n),
                                    db_base.dynamic_cpu_seconds,
                                )
                        if profile.energy_costs is not None and not db_energy_zero_cost:
                            de_poly = profile.energy_costs.cost_poly(
                                Counter(), Counter(), Counter(), da_delta, float(mix_requests)
                            )
                            svc_energy_poly[db_name] = poly_add(
                                svc_energy_poly.get(db_name, {}), de_poly
                            )
                            ep_energy_poly = poly_add(ep_energy_poly, de_poly)
                    db_pair = _classify_cpu(
                        in_mix=in_mix,
                        gaps=gaps,
                        has_baseline=db_has_base,
                        zero_unit_cost=db_zero_cost,
                        any_rises=da_rises,
                        loop_amplified=da_loop,
                        suppression_allowed=suppression_allowed,
                        noise_band=db_base.noise_band_percent if db_base is not None else None,
                        cpu_pct=db_cpu_pct,
                    )
                    finding_pairs.append(db_pair)

            combined_pair = _combine_status(finding_pairs)
            key_statuses[(entry_service, method, path, service)] = combined_pair
            ep_statuses.append(combined_pair)

        ep_status, ep_severity = _combine_status(ep_statuses)
        ep_cpu_pct = (
            _pct_range(poly_extrema(ep_cpu_poly, low_n, high_n), profile.total_dynamic_cpu_seconds)
            if in_mix and not ep_zero_cost
            else None
        )
        ep_energy_pct = (
            _pct_range(poly_extrema(ep_energy_poly, low_n, high_n), profile.total_dynamic_joules)
            if in_mix and profile.energy_costs is not None and not ep_energy_zero_cost
            else None
        )
        if ep_status in ("calibrated", "within_noise"):
            overall_cpu_poly = poly_add(overall_cpu_poly, ep_cpu_poly)
            has_overall_cpu_mix = True
            if profile.energy_costs is not None and not ep_energy_zero_cost:
                overall_energy_poly = poly_add(overall_energy_poly, ep_energy_poly)
                has_overall_energy_mix = True
        if ep_status == "incomplete":
            ep_reason = (
                f"Call trace is missing {gaps} cross-service {'link' if gaps == 1 else 'links'}"
            )
        elif ep_status == "uncalibrated":
            if not in_mix:
                ep_reason = "The load test sent no traffic to this route"
            elif ep_zero_cost:
                ep_reason = (
                    "Calibration gave at least one changed work category a zero fitted CPU cost"
                )
            elif ep_missing_baseline:
                ep_reason = (
                    "Affected service had no active CPU baseline recorded during calibration"
                )
            else:
                ep_reason = "Could not calibrate"
        elif ep_status == "within_noise":
            ep_reason = "Estimated CPU impact stays within normal run-to-run background noise"
        elif ep_loop:
            ep_reason = "Work increases inside a loop (impact grows as item count increases)"
        elif not suppression_allowed:
            ep_reason = "MAZE estimated the CPU change and kept warnings for small changes"
        else:
            ep_reason = "Estimated CPU impact exceeds normal run-to-run background noise"

        endpoint_rows.append(
            EndpointAssessment(
                entry_service=entry_service,
                method=method,
                path=path,
                status=ep_status,
                severity=ep_severity,
                loop_amplified=ep_loop,
                coverage_gaps=gaps,
                mix_requests=mix_requests,
                estimated_cpu_change_percent_range=ep_cpu_pct,
                estimated_energy_change_percent_range=ep_energy_pct,
                affected_services=tuple(dict.fromkeys(ep_affected)),
                reason=ep_reason,
            )
        )

    for label_kind, entry_list, profiles_map in (
        ("added", added_entries, after),
        ("removed", removed_entries, before),
    ):
        for entry in entry_list:
            prof = profiles_map[entry]
            endpoint_rows.append(
                EndpointAssessment(
                    entry_service=entry[0],
                    method=entry[1],
                    path=entry[2],
                    status="unassessed",
                    severity="info",
                    loop_amplified=False,
                    coverage_gaps=len(prof.coverage),
                    mix_requests=resolved_counts.get(entry, 0),
                    estimated_cpu_change_percent_range=None,
                    estimated_energy_change_percent_range=None,
                    affected_services=tuple(sorted(prof.demand.keys())),
                    reason=(
                        "Route exists only in the modified version"
                        if label_kind == "added"
                        else "Route exists only in the baseline"
                    ),
                )
            )

    service_rows: list[ServiceImpact] = []
    for service in svc_role:
        deltas_list = svc_deltas[service]
        merged: dict[str, Count] = {}
        for d_map in deltas_list:
            for label, poly in d_map.items():
                merged[label] = _combine_deltas([merged.get(label, Counter()), poly])
        rendered = {label: render(poly) for label, poly in merged.items() if poly}
        any_rises_svc = any(rises(poly) for poly in merged.values())
        baseline = profile.services.get(service)
        has_base = baseline is not None and baseline.dynamic_cpu_seconds > 0
        svc_c_poly = svc_cpu_poly.get(service)
        svc_e_poly = svc_energy_poly.get(service)
        cpu_pct = (
            _pct_range(poly_extrema(svc_c_poly, low_n, high_n), baseline.dynamic_cpu_seconds)
            if (
                svc_c_poly is not None
                and baseline is not None
                and not svc_zero_cost.get(service, False)
            )
            else None
        )
        e_pct = (
            _pct_range(poly_extrema(svc_e_poly, low_n, high_n), baseline.dynamic_joules)
            if (
                svc_e_poly is not None
                and baseline is not None
                and profile.energy_costs is not None
                and not svc_energy_zero_cost.get(service, False)
            )
            else None
        )
        status, severity = _classify_cpu(
            in_mix=svc_in_mix.get(service, False),
            gaps=svc_gaps.get(service, 0),
            has_baseline=has_base,
            zero_unit_cost=svc_zero_cost.get(service, False),
            any_rises=any_rises_svc,
            loop_amplified=svc_loop.get(service, False),
            suppression_allowed=suppression_allowed,
            noise_band=baseline.noise_band_percent if baseline is not None else None,
            cpu_pct=cpu_pct,
        )
        service_rows.append(
            ServiceImpact(
                service=service,
                role=svc_role[service],
                status=status,
                severity=severity,
                loop_amplified=svc_loop.get(service, False),
                coverage_gaps=svc_gaps.get(service, 0),
                noise_band_percent=baseline.noise_band_percent if baseline is not None else None,
                cpu_change_percent_range=cpu_pct,
                energy_change_percent_range=e_pct,
                structural_deltas=rendered,
            )
        )

    service_rows.sort(
        key=lambda row: (
            _SEVERITY_PRIORITY[row.severity],
            -max(_max_abs(row.cpu_change_percent_range), _max_abs(row.energy_change_percent_range)),
            row.service,
        )
    )
    endpoint_rows.sort(
        key=lambda row: (
            _SEVERITY_PRIORITY[row.severity],
            -max(
                _max_abs(row.estimated_cpu_change_percent_range),
                _max_abs(row.estimated_energy_change_percent_range),
            ),
            row.entry_service,
            row.method,
            row.path,
        )
    )

    overall_cpu_pct = (
        _pct_range(poly_extrema(overall_cpu_poly, low_n, high_n), profile.total_dynamic_cpu_seconds)
        if has_overall_cpu_mix
        else None
    )
    overall_energy_pct = (
        _pct_range(poly_extrema(overall_energy_poly, low_n, high_n), profile.total_dynamic_joules)
        if has_overall_energy_mix and profile.energy_costs is not None
        else None
    )

    status_counts = Counter(row.status for row in endpoint_rows)
    for st in ("calibrated", "within_noise", "uncalibrated", "incomplete", "unassessed"):
        status_counts.setdefault(st, 0)

    partial_assessment = bool(
        unmatched_mix_requests
        or added_entries
        or removed_entries
        or status_counts["uncalibrated"]
        or status_counts["incomplete"]
    )

    return EnergyAssessment(
        profile_revision=profile.calibration_revision,
        application=profile.provenance.application,
        deployment=profile.provenance.deployment,
        workload=profile.provenance.workload,
        created_at=profile.created_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        age_days=age_days,
        max_age_days=profile.max_age_days,
        stale=stale,
        recalibration_needed=profile.drift.recalibration_needed,
        suppression_allowed=suppression_allowed,
        held_out_validated=profile.held_out_validated,
        drift_status=profile.drift.status,
        drift_reason=profile.drift.reason,
        meter=profile.meter,
        metric_basis=profile.metric_basis,
        scope=profile.scope,
        energy_attribution_basis=profile.energy_attribution_basis,
        energy_qualified=profile.energy_qualified,
        n=profile.n,
        n_range=profile.n_range,
        overall_cpu_change_percent_range=overall_cpu_pct,
        overall_energy_change_percent_range=overall_energy_pct,
        partial_assessment=partial_assessment,
        unmatched_mix_requests=unmatched_mix_requests,
        added_endpoints=len(added_entries),
        removed_endpoints=len(removed_entries),
        services=tuple(service_rows),
        endpoints=tuple(endpoint_rows),
        key_statuses=key_statuses,
        status_counts=dict(status_counts),
        loop_amplified_count=loop_amplified_count,
    )
