from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from calibrate import (
    calibrate,
    calibrate_snapshot,
    check_drift,
    exercised,
    exercised_from_profiles,
    resolve_mix_counts,
    validate_held_out,
)

REV_A = "a" * 40
REV_B = "b" * 40
REV_C = "c" * 40
CPU_WEIGHTS = {"requests": 0.01, "data_accesses": 0.02, "statements": 0.001, "database": 0.03}
ENERGY_WEIGHTS = {"requests": 0.20, "data_accesses": 0.40, "statements": 0.02, "database": 0.60}


def _finding(entry, method, path, service, **values):
    entities = [
        {"label": "Entry endpoint", "value": f"{entry} {method} {path}"},
        {"label": "Service", "value": service},
    ]
    entities += [{"label": k.replace("_", " "), "value": v} for k, v in values.items()]
    return {
        "severity": "WARNING",
        "presentation": {"identity": [entry, method, path, service], "entities": entities},
    }


DIFF_REPORT = {
    "reports": [
        {
            "pillar": "energy",
            "baseline_revision": REV_A,
            "source_revision": REV_B,
            "route_inventory": [["a", "GET", "/a/{id}"], ["c", "GET", "/c"], ["d", "GET", "/d"]],
            "results": [
                {
                    "violations": [
                        _finding("a", "GET", "/a/{id}", "a", statements="+10", data_accesses="+1"),
                        _finding(
                            "a",
                            "GET",
                            "/a/{id}",
                            "b",
                            **{"requests_GET_/b": "+1", "statements": "+4n"},
                        ),
                        _finding("a", "GET", "/a/{id}", "c", **{"requests_GET_/c": "+3"}),
                    ]
                }
            ],
        }
    ]
}

PROFILES_DOC = {
    "schema_version": 1,
    "profiles": [
        {
            "service": "a",
            "method": "GET",
            "path": "/a/{id}",
            "coverage_gaps": 0,
            "demand": {
                "a": {
                    "requests": {"GET /a/{id}": "+1"},
                    "data_accesses": "+2",
                    "statements": "+10",
                },
                "b": {"requests": {"GET /b": "+1"}, "data_accesses": "+1", "statements": "+5n"},
            },
        },
        {
            "service": "c",
            "method": "GET",
            "path": "/c",
            "coverage_gaps": 0,
            "demand": {
                "c": {"requests": {"GET /c": "+1"}, "data_accesses": "+1", "statements": "+20"},
            },
        },
        {
            "service": "d",
            "method": "GET",
            "path": "/d",
            "coverage_gaps": 0,
            "demand": {
                "d": {"requests": {"GET /d": "+1"}, "data_accesses": "+0", "statements": "+5"},
            },
        },
    ],
}

MIX = {
    "requests": {"a GET /a/42": 100, "c GET /c": 50, "d GET /d": 40},
    "databases": {"db": ["a", "b", "c", "d"]},
}


def _write_run(
    directory: Path,
    name: str,
    base_cpu: dict[str, float],
    cand_cpu: dict[str, float],
    *,
    base_energy: dict[str, float] | None = None,
    cand_energy: dict[str, float] | None = None,
    device: str | None = "host:2:cpu-package+dram",
    gross_cpu_noise: dict[str, float] | None = None,
    dynamic_cpu_noise: dict[str, float] | None = None,
    inconclusive: str | None = None,
    use_cycles_energy: bool = True,
    repeat_pairs: int = 1,
    baseline_revision: str | None = REV_A,
    candidate_revision: str | None = REV_B,
    gross_cp_only: float | None = None,
    include_service_dynamic: bool = True,
) -> Path:
    run = directory / name
    run.mkdir(parents=True, exist_ok=True)
    pairs = []
    for idx in range(repeat_pairs):
        b_tot_cpu = sum(base_cpu.values())
        c_tot_cpu = sum(cand_cpu.values())
        if gross_cp_only is not None:
            b_leg: dict = {"device": device, "cpu_seconds": b_tot_cpu}
            c_leg: dict = {"device": device, "cpu_seconds": c_tot_cpu}
            cp: dict[str, float | None] = {"cpu_seconds": gross_cp_only}
        else:
            b_leg = {"device": device, "dynamic_cpu_seconds": b_tot_cpu}
            c_leg = {"device": device, "dynamic_cpu_seconds": c_tot_cpu}
            if include_service_dynamic:
                b_leg["service_dynamic_cpu_seconds"] = base_cpu
                c_leg["service_dynamic_cpu_seconds"] = cand_cpu
            cp = {
                "dynamic_cpu_seconds": 100.0 * (c_tot_cpu / b_tot_cpu - 1.0) if b_tot_cpu else None,
                "dynamic_joules": (
                    None
                    if (
                        inconclusive
                        or base_energy is None
                        or cand_energy is None
                        or not sum(base_energy.values())
                    )
                    else 100.0 * (sum(cand_energy.values()) / sum(base_energy.values()) - 1.0)
                ),
            }
        if base_energy is not None and cand_energy is not None:
            b_tot_e = sum(base_energy.values())
            c_tot_e = sum(cand_energy.values())
            key = (
                "service_dynamic_joules_by_cycles"
                if use_cycles_energy
                else "service_dynamic_joules"
            )
            b_leg[key] = base_energy
            c_leg[key] = cand_energy
            if use_cycles_energy:
                b_leg["service_dynamic_joules"] = {s: v * 0.5 for s, v in base_energy.items()}
                c_leg["service_dynamic_joules"] = {s: v * 0.5 for s, v in cand_energy.items()}
            b_leg["dynamic_joules"] = b_tot_e
            c_leg["dynamic_joules"] = c_tot_e
        computed_dyn_noise = (
            dynamic_cpu_noise
            if dynamic_cpu_noise is not None
            else {
                s: (100.0 * (cand_cpu[s] / base_cpu[s] - 1.0) if base_cpu[s] else 0.0)
                for s in base_cpu
            }
        )
        pairs.append(
            {
                "pair": f"pair-{idx + 1}",
                "baseline": b_leg,
                "candidate": c_leg,
                "change_percent": cp,
                "energy_inconclusive": inconclusive,
                "service_cpu_change_percent": gross_cpu_noise
                if gross_cpu_noise is not None
                else computed_dyn_noise,
                "service_dynamic_cpu_change_percent": computed_dyn_noise
                if (gross_cp_only is None and include_service_dynamic)
                else None,
            }
        )
    report_doc: dict = {"pairs": pairs}
    if baseline_revision or candidate_revision:
        report_doc["revisions"] = {"baseline": baseline_revision, "candidate": candidate_revision}
    (run / "report.json").write_text(json.dumps(report_doc))
    return run


class CalibrateProfileTests(unittest.TestCase):
    def test_delta_mode_recovers_cpu_and_energy_costs_and_skips_inconclusive(self):
        base_cpu = {"a": 10.0, "b": 8.0, "c": 6.0, "db": 4.0}
        base_energy = {s: v * 20.0 for s, v in base_cpu.items()}
        delta_cpu = {"a": 3.0, "b": 1.8, "c": 3.0, "db": 3.0}
        delta_energy = {s: v * 20.0 for s, v in delta_cpu.items()}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clean_c = _write_run(
                root,
                "clean-c",
                base_cpu,
                {s: base_cpu[s] + delta_cpu[s] for s in base_cpu},
                base_energy=base_energy,
                cand_energy={s: base_energy[s] + delta_energy[s] for s in base_energy},
                repeat_pairs=10,
            )
            noisy_c = _write_run(
                root,
                "noisy-c",
                base_cpu,
                {s: base_cpu[s] + delta_cpu[s] for s in base_cpu},
                base_energy=base_energy,
                cand_energy={s: base_energy[s] + 999.0 for s in base_energy},
                inconclusive="Idle power differs",
            )
            # Gross CPU noise differs intentionally from paired dynamic CPU noise.
            u_run = _write_run(
                root,
                "u",
                base_cpu,
                base_cpu,
                base_energy=base_energy,
                cand_energy=base_energy,
                gross_cpu_noise={"a": 1.0, "b": 1.0, "c": 1.0, "db": 1.0},
                dynamic_cpu_noise={"a": 2.5, "b": 4.0, "c": 1.5, "db": 3.0},
                repeat_pairs=10,
            )
            held_run = _write_run(
                root,
                "held",
                base_cpu,
                {s: base_cpu[s] + delta_cpu[s] for s in base_cpu},
                base_energy=base_energy,
                cand_energy={s: base_energy[s] + delta_energy[s] for s in base_energy},
            )
            profile = calibrate(
                [(DIFF_REPORT, MIX, [clean_c, noisy_c], [u_run])],
                2.0,
                calibration_revision=REV_A,
                application="app",
                deployment="compose",
                workload="mix-1",
                held_out=(DIFF_REPORT, [held_run]),
            )

        self.assertEqual(profile["schema_version"], 1)
        self.assertEqual(
            profile["host"],
            {
                "meter": "rapl",
                "metric_basis": "cpu_seconds+rapl_joules",
                "scope": "cpu-package+dram",
                "energy_attribution_basis": "cycle_weighted_rapl_attribution",
            },
        )
        self.assertEqual(profile["provenance"]["source_revision"], REV_A)
        self.assertEqual(profile["baselines"]["noise_band_basis"], "paired_dynamic_cpu_percent")
        # Noise band comes strictly from paired dynamic CPU %, not gross CPU %.
        self.assertEqual(profile["baselines"]["services"]["b"]["noise_band_percent"], 4.0)
        self.assertTrue(profile["quality"]["energy_qualified"])
        self.assertTrue(profile["quality"]["held_out_validated"])
        self.assertEqual(profile["quality"]["held_out"]["status"], "passed")
        for f, expected in CPU_WEIGHTS.items():
            self.assertAlmostEqual(profile["unit_costs"]["cpu_seconds"][f], expected, places=5)
        for f, expected in ENERGY_WEIGHTS.items():
            self.assertAlmostEqual(profile["unit_costs"]["dynamic_joules"][f], expected, places=4)

    def test_snapshot_mode_rejects_empty_and_collinear_fits_and_accepts_extra_cases(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = _write_run(root, "r", {"a": 5.0}, {"a": 5.0}, device=None)
            with self.assertRaisesRegex(ValueError, "zero services"):
                calibrate_snapshot(
                    PROFILES_DOC,
                    {"requests": {"a GET /missing": 10}, "databases": {}},
                    [run],
                    n=2.0,
                )

        collinear_profiles = {
            "schema_version": 1,
            "profiles": [
                {
                    "service": "s1",
                    "method": "GET",
                    "path": "/s1",
                    "coverage_gaps": 0,
                    "demand": {
                        "s1": {
                            "requests": {"GET /s1": "+1"},
                            "data_accesses": "+1",
                            "statements": "+10",
                        }
                    },
                },
                {
                    "service": "s2",
                    "method": "GET",
                    "path": "/s2",
                    "coverage_gaps": 0,
                    "demand": {
                        "s2": {
                            "requests": {"GET /s2": "+1"},
                            "data_accesses": "+1",
                            "statements": "+20",
                        }
                    },
                },
                {
                    "service": "s3",
                    "method": "GET",
                    "path": "/s3",
                    "coverage_gaps": 0,
                    "demand": {
                        "s3": {
                            "requests": {"GET /s3": "+1"},
                            "data_accesses": "+1",
                            "statements": "+30",
                        }
                    },
                },
            ],
        }
        collinear_mix = {
            "requests": {"s1 GET /s1": 100, "s2 GET /s2": 200, "s3 GET /s3": 50},
            "databases": {},
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            c_rows = exercised_from_profiles(collinear_profiles, collinear_mix, 1.0)
            c_cpu = {s: sum(CPU_WEIGHTS[f] * r[f] for f in CPU_WEIGHTS) for s, r in c_rows.items()}
            c_run = _write_run(root, "collinear", c_cpu, c_cpu, device=None)
            with self.assertRaisesRegex(ValueError, "collinear"):
                calibrate_snapshot(collinear_profiles, collinear_mix, [c_run], n=1.0)

            varied_profiles = {
                "schema_version": 1,
                "profiles": [
                    *collinear_profiles["profiles"],
                    {
                        "service": "s4",
                        "method": "GET",
                        "path": "/s4",
                        "coverage_gaps": 0,
                        "demand": {
                            "s4": {
                                "requests": {"GET /s4": "+1"},
                                "data_accesses": "+3",
                                "statements": "+5",
                            }
                        },
                    },
                ],
            }
            mix_extra = {
                "requests": {"s4 GET /s4": 100, "s1 GET /s1": 50},
                "databases": {"db": ["s1", "s4"]},
            }
            rows_1 = exercised_from_profiles(varied_profiles, collinear_mix, 1.0)
            cpu_1 = {s: sum(CPU_WEIGHTS[f] * r[f] for f in CPU_WEIGHTS) for s, r in rows_1.items()}
            run_1 = _write_run(root, "run1", cpu_1, cpu_1, device=None)

            rows_2 = exercised_from_profiles(varied_profiles, mix_extra, 1.0)
            cpu_2 = {s: sum(CPU_WEIGHTS[f] * r[f] for f in CPU_WEIGHTS) for s, r in rows_2.items()}
            run_2 = _write_run(root, "run2", cpu_2, cpu_2, device=None)

            profile = calibrate_snapshot(
                varied_profiles,
                collinear_mix,
                [run_1],
                extra_cases=[(mix_extra, [run_2])],
                n=1.0,
                calibration_revision=REV_A,
            )
            for f, expected in CPU_WEIGHTS.items():
                self.assertAlmostEqual(profile["unit_costs"]["cpu_seconds"][f], expected, places=5)

    def test_snapshot_mode_canonical_route_specificity_prevents_double_counting(self):
        entries = [("svc", "GET", "/items/special"), ("svc", "GET", "/items/{id}")]
        mix = {"requests": {"svc GET /items/special": 300, "svc GET /items/42": 100}}
        counts, unmatched = resolve_mix_counts(mix, entries)
        self.assertEqual(unmatched, [])
        self.assertEqual(
            counts,
            {("svc", "GET", "/items/special"): 300, ("svc", "GET", "/items/{id}"): 100},
        )

    def test_resolve_mix_counts_matches_any_verb_with_exact_verb_priority(self):
        entries = [
            ("customers", "ANY", "/owners"),
            ("customers", "ANY", "/owners/{ownerId}"),
            ("vets", "GET", "/vets"),
            ("vets", "ANY", "/vets"),
        ]
        mix = {
            "requests": {
                "customers GET /owners": 40,
                "customers POST /owners": 25,
                "customers PUT /owners/6": 15,
                "vets GET /vets": 60,
            }
        }
        counts, unmatched = resolve_mix_counts(mix, entries)
        self.assertEqual(unmatched, [])
        self.assertEqual(
            counts,
            {
                ("customers", "ANY", "/owners"): 65,
                ("customers", "ANY", "/owners/{ownerId}"): 15,
                ("vets", "GET", "/vets"): 60,
            },
        )

    def test_snapshot_mode_works_with_rapl_and_cloud_cpu_only(self):
        rows = exercised_from_profiles(PROFILES_DOC, MIX, 2.0)
        cpu_vals = {s: sum(CPU_WEIGHTS[f] * r[f] for f in CPU_WEIGHTS) for s, r in rows.items()}
        energy_vals = {
            s: sum(ENERGY_WEIGHTS[f] * r[f] for f in ENERGY_WEIGHTS) for s, r in rows.items()
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rapl_run = _write_run(
                root,
                "rapl",
                cpu_vals,
                cpu_vals,
                base_energy=energy_vals,
                cand_energy=energy_vals,
                device="host:2:cpu-package+dram",
                dynamic_cpu_noise={"a": 3.0, "b": 2.0, "c": 4.0, "d": 2.0, "db": 1.5},
            )
            rapl_profile = calibrate_snapshot(
                PROFILES_DOC, MIX, [rapl_run], n=2.0, calibration_revision=REV_A
            )
            cloud_run = _write_run(
                root,
                "cloud",
                cpu_vals,
                cpu_vals,
                base_energy=None,
                cand_energy=None,
                device=None,
                dynamic_cpu_noise={"a": 6.0, "b": 5.0, "c": 4.0, "d": 3.0, "db": 3.0},
            )
            cloud_profile = calibrate_snapshot(
                PROFILES_DOC, MIX, [cloud_run], n=2.0, calibration_revision=REV_A
            )

        self.assertEqual(rapl_profile["quality"]["fit_mode"], "snapshot")
        self.assertFalse(rapl_profile["quality"]["held_out_validated"])
        self.assertEqual(rapl_profile["host"]["metric_basis"], "cpu_seconds+rapl_joules")
        for f, expected in CPU_WEIGHTS.items():
            self.assertAlmostEqual(rapl_profile["unit_costs"]["cpu_seconds"][f], expected, places=5)
        for f, expected in ENERGY_WEIGHTS.items():
            self.assertAlmostEqual(
                rapl_profile["unit_costs"]["dynamic_joules"][f], expected, places=4
            )
        self.assertEqual(
            cloud_profile["host"],
            {
                "meter": "none",
                "metric_basis": "cpu_seconds",
                "scope": "cpu-only",
                "energy_attribution_basis": None,
            },
        )
        self.assertIsNone(cloud_profile["unit_costs"]["dynamic_joules"])

    def test_drift_check_validates_provenance_mix_scope_and_magnitude(self):
        base_cpu = {"a": 10.0, "b": 10.0, "c": 10.0, "db": 10.0}
        prev = {
            "calibration_revision": REV_A,
            "provenance": {
                "application": "shop",
                "deployment": "compose",
                "workload": "mix-1",
                "source_revision": REV_A,
                "workload_mix_sha256": json.loads(json.dumps("")) if False else None,
            },
            "host": {"meter": "rapl", "scope": "cpu-package+dram"},
            "n": 2.0,
            "unit_costs": {"cpu_seconds": CPU_WEIGHTS, "dynamic_joules": ENERGY_WEIGHTS},
            "workload_mix": MIX,
            "baselines": {
                "total_dynamic_cpu_seconds": 40.0,
                "total_dynamic_joules": 800.0,
                "services": {s: {"dynamic_cpu_seconds": v} for s, v in base_cpu.items()},
            },
        }
        del prev["provenance"]["workload_mix_sha256"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ok_run = _write_run(
                root,
                "ok",
                base_cpu,
                {s: v * 1.25 for s, v in base_cpu.items()},
                base_energy={s: v * 20.0 for s, v in base_cpu.items()},
                cand_energy={s: v * 25.0 for s, v in base_cpu.items()},
                device="host:2:cpu-package+dram",
            )
            wrong_meter_run = _write_run(
                root, "cloud", base_cpu, {s: v * 1.25 for s, v in base_cpu.items()}, device=None
            )
            bad_mag = _write_run(
                root,
                "mag",
                base_cpu,
                {s: v * 1.60 for s, v in base_cpu.items()},
                device="host:2:cpu-package+dram",
            )
            wrong_rev_run = _write_run(
                root,
                "wrong-rev",
                base_cpu,
                {s: v * 1.25 for s, v in base_cpu.items()},
                device="host:2:cpu-package+dram",
                baseline_revision=REV_A,
                candidate_revision=REV_C,
            )
            gross_only_run = _write_run(
                root,
                "gross-only",
                base_cpu,
                {s: v * 1.25 for s, v in base_cpu.items()},
                device="host:2:cpu-package+dram",
                gross_cp_only=25.0,
            )
            no_svc_run = _write_run(
                root,
                "no-svc",
                base_cpu,
                {s: v * 1.25 for s, v in base_cpu.items()},
                base_energy={s: v * 20.0 for s, v in base_cpu.items()},
                cand_energy={s: v * 25.0 for s, v in base_cpu.items()},
                device="host:2:cpu-package+dram",
                include_service_dynamic=False,
            )
            unrelated_svc_run = _write_run(
                root,
                "unrelated-svc",
                {"other": 10.0},
                {"other": 12.5},
                device="host:2:cpu-package+dram",
            )

            ok = check_drift(
                prev,
                DIFF_REPORT,
                [ok_run],
                baseline_revision=REV_A,
                current_revision=REV_B,
                current_mix=MIX,
                tolerance_percent=15.0,
            )
            self.assertEqual(ok["status"], "ok")
            self.assertFalse(ok["recalibration_needed"])

            incompat_same = check_drift(prev, DIFF_REPORT, [ok_run], current_revision=REV_A)
            self.assertEqual(incompat_same["status"], "incompatible")

            incompat_rev = check_drift(
                prev
                | {"calibration_revision": "unknown", "provenance": {"source_revision": "unknown"}},
                DIFF_REPORT,
                [ok_run],
                current_revision=REV_B,
            )
            self.assertEqual(incompat_rev["status"], "incompatible")
            self.assertTrue(incompat_rev["recalibration_needed"])

            incompat_base = check_drift(
                prev, DIFF_REPORT, [ok_run], baseline_revision=REV_B, current_revision=REV_B
            )
            self.assertEqual(incompat_base["status"], "incompatible")

            incompat_diff = check_drift(prev, DIFF_REPORT, [ok_run], current_revision=REV_C)
            self.assertEqual(incompat_diff["status"], "incompatible")

            incompat_run_rev = check_drift(
                prev, DIFF_REPORT, [wrong_rev_run], current_revision=REV_B
            )
            self.assertEqual(incompat_run_rev["status"], "incompatible")

            incompat_no_svc = check_drift(prev, DIFF_REPORT, [no_svc_run], current_revision=REV_B)
            self.assertEqual(incompat_no_svc["status"], "incompatible")

            incompat_unrelated_svc = check_drift(
                prev, DIFF_REPORT, [unrelated_svc_run], current_revision=REV_B
            )
            self.assertEqual(incompat_unrelated_svc["status"], "incompatible")

            incompat_gross = check_drift(
                prev, DIFF_REPORT, [gross_only_run], current_revision=REV_B
            )
            self.assertEqual(incompat_gross["status"], "incompatible")

            incompat_empty = check_drift(
                prev,
                {
                    "reports": [
                        {
                            "pillar": "energy",
                            "baseline_revision": REV_A,
                            "source_revision": REV_B,
                            "results": [],
                        }
                    ]
                },
                [ok_run],
                current_revision=REV_B,
            )
            self.assertEqual(incompat_empty["status"], "incompatible")

            incompat_mix = check_drift(
                prev,
                DIFF_REPORT,
                [ok_run],
                current_revision=REV_B,
                current_mix={"requests": {"a GET /a/42": 999}, "databases": {}},
            )
            self.assertEqual(incompat_mix["status"], "incompatible")

            incompat_scope = check_drift(
                prev, DIFF_REPORT, [wrong_meter_run], current_revision=REV_B
            )
            self.assertEqual(incompat_scope["status"], "incompatible")

            mag = check_drift(
                prev, DIFF_REPORT, [bad_mag], current_revision=REV_B, tolerance_percent=15.0
            )
            self.assertEqual(mag["status"], "drift_detected")
            self.assertTrue(mag["recalibration_needed"])

    def test_validate_held_out_rejects_empty_unmatched_gross_cpu_small_effect_and_bad_revisions(
        self,
    ):
        rows = exercised_from_profiles(PROFILES_DOC, MIX, 2.0)
        cpu_vals = {s: sum(CPU_WEIGHTS[f] * r[f] for f in CPU_WEIGHTS) for s, r in rows.items()}
        held_delta = {"a": 3.0, "b": 1.8, "c": 3.0, "db": 3.0}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = _write_run(root, "run", cpu_vals, cpu_vals, device=None)
            profile = calibrate_snapshot(
                PROFILES_DOC, MIX, [run], n=2.0, calibration_revision=REV_A
            )

            empty_diff = {
                "reports": [
                    {
                        "pillar": "energy",
                        "baseline_revision": REV_A,
                        "source_revision": REV_B,
                        "results": [],
                    }
                ]
            }
            good_held_run = _write_run(
                root,
                "held-good",
                cpu_vals,
                {s: cpu_vals.get(s, 1.0) + held_delta.get(s, 0.0) for s in cpu_vals},
                device=None,
                baseline_revision=REV_A,
                candidate_revision=REV_B,
            )
            empty_res = validate_held_out(profile, empty_diff, [good_held_run])
            self.assertEqual(empty_res["status"], "failed")
            self.assertIn("no matched non-zero", empty_res["reason"])

            gross_run = _write_run(
                root,
                "held-gross",
                cpu_vals,
                {s: cpu_vals.get(s, 1.0) + held_delta.get(s, 0.0) for s in cpu_vals},
                device=None,
                gross_cp_only=20.0,
                baseline_revision=REV_A,
                candidate_revision=REV_B,
            )
            gross_res = validate_held_out(profile, DIFF_REPORT, [gross_run])
            self.assertEqual(gross_res["status"], "failed")
            self.assertIn("dynamic_cpu_seconds", gross_res["reason"])

            tiny_run = _write_run(
                root,
                "held-tiny",
                cpu_vals,
                {s: v * 1.002 for s, v in cpu_vals.items()},
                device=None,
                baseline_revision=REV_A,
                candidate_revision=REV_B,
            )
            tiny_res = validate_held_out(profile, DIFF_REPORT, [tiny_run])
            self.assertEqual(tiny_res["status"], "failed")

            bad_rev_run = _write_run(
                root,
                "held-bad-rev",
                cpu_vals,
                {s: cpu_vals.get(s, 1.0) + held_delta.get(s, 0.0) for s in cpu_vals},
                device=None,
                baseline_revision=REV_A,
                candidate_revision=REV_C,
            )
            bad_rev_res = validate_held_out(profile, DIFF_REPORT, [bad_rev_run])
            self.assertEqual(bad_rev_res["status"], "failed")
            self.assertIn("revisions", bad_rev_res["reason"])

            no_rev_diff = {
                "reports": [
                    {
                        "pillar": "energy",
                        "route_inventory": DIFF_REPORT["reports"][0]["route_inventory"],
                        "results": DIFF_REPORT["reports"][0]["results"],
                    }
                ]
            }
            no_rev_run = _write_run(
                root,
                "held-no-rev",
                cpu_vals,
                {s: cpu_vals.get(s, 1.0) + held_delta.get(s, 0.0) for s in cpu_vals},
                device=None,
                baseline_revision=None,
                candidate_revision=None,
            )
            self.assertEqual(
                validate_held_out(profile, no_rev_diff, [no_rev_run])["status"], "failed"
            )

            # Missing per-service dynamic CPU metadata must fail even if aggregate dynamic CPU % matches.
            no_svc_run = _write_run(
                root,
                "held-no-svc",
                cpu_vals,
                {s: cpu_vals.get(s, 1.0) + held_delta.get(s, 0.0) for s in cpu_vals},
                device=None,
                baseline_revision=REV_A,
                candidate_revision=REV_B,
                include_service_dynamic=False,
            )
            no_svc_res = validate_held_out(profile, DIFF_REPORT, [no_svc_run])
            self.assertEqual(no_svc_res["status"], "failed")
            self.assertIn("per-service dynamic CPU", no_svc_res["reason"])

            # Diff and run agreeing on REV_B -> REV_C while profile was calibrated on REV_A must fail closed.
            unbound_diff = {
                "reports": [
                    DIFF_REPORT["reports"][0]
                    | {"baseline_revision": REV_B, "source_revision": REV_C}
                ]
            }
            unbound_run = _write_run(
                root,
                "held-unbound",
                cpu_vals,
                {s: cpu_vals.get(s, 1.0) + held_delta.get(s, 0.0) for s in cpu_vals},
                device=None,
                baseline_revision=REV_B,
                candidate_revision=REV_C,
            )
            unbound_res = validate_held_out(profile, unbound_diff, [unbound_run])
            self.assertEqual(unbound_res["status"], "failed")
            self.assertIn("does not match profile calibration revision", unbound_res["reason"])

            unrelated_run = _write_run(
                root,
                "held-unrelated",
                {"other": 10.0},
                {"other": 14.0},
                device=None,
                baseline_revision=REV_A,
                candidate_revision=REV_B,
            )
            unrelated_res = validate_held_out(profile, DIFF_REPORT, [unrelated_run])
            self.assertEqual(unrelated_res["status"], "failed")

            ok_res = validate_held_out(profile, DIFF_REPORT, [good_held_run])
            self.assertEqual(ok_res["status"], "passed")
            self.assertIsNone(ok_res["reason"])

    def test_null_onesided_nonfinite_and_disjoint_three_way_service_overlap_fail_closed(self):
        rows = exercised_from_profiles(PROFILES_DOC, MIX, 2.0)
        cpu_vals = {s: sum(CPU_WEIGHTS[f] * r[f] for f in CPU_WEIGHTS) for s, r in rows.items()}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snap_run = _write_run(
                root,
                "snap",
                cpu_vals,
                cpu_vals,
                device=None,
                baseline_revision=REV_A,
                candidate_revision=REV_A,
            )
            profile = calibrate_snapshot(
                PROFILES_DOC, MIX, [snap_run], n=2.0, calibration_revision=REV_A
            )
            prev = profile | {"provenance": profile["provenance"] | {"source_revision": REV_A}}

            def custom_run(name: str, pair_override: dict) -> Path:
                r = root / name
                r.mkdir()
                (r / "report.json").write_text(
                    json.dumps(
                        {
                            "revisions": {"baseline": REV_A, "candidate": REV_B},
                            "pairs": [pair_override],
                        }
                    )
                )
                return r

            null_run = custom_run(
                "null-svc",
                {
                    "pair": "pair-1",
                    "baseline": {
                        "device": None,
                        "dynamic_cpu_seconds": 10.0,
                        "service_dynamic_cpu_seconds": {"a": None},
                    },
                    "candidate": {
                        "device": None,
                        "dynamic_cpu_seconds": 13.85,
                        "service_dynamic_cpu_seconds": {"a": None},
                    },
                    "change_percent": {"dynamic_cpu_seconds": 38.5},
                    "service_dynamic_cpu_change_percent": {"a": None},
                },
            )
            self.assertEqual(
                validate_held_out(profile, DIFF_REPORT, [null_run])["status"], "failed"
            )
            self.assertEqual(
                check_drift(prev, DIFF_REPORT, [null_run], current_revision=REV_B)["status"],
                "incompatible",
            )

            onesided_run = custom_run(
                "onesided",
                {
                    "pair": "pair-1",
                    "baseline": {
                        "device": None,
                        "dynamic_cpu_seconds": 10.0,
                        "service_dynamic_cpu_seconds": {"a": 10.0},
                    },
                    "candidate": {
                        "device": None,
                        "dynamic_cpu_seconds": 13.85,
                        "service_dynamic_cpu_seconds": {},
                    },
                    "change_percent": {"dynamic_cpu_seconds": 38.5},
                    "service_dynamic_cpu_change_percent": None,
                },
            )
            self.assertEqual(
                validate_held_out(profile, DIFF_REPORT, [onesided_run])["status"], "failed"
            )
            self.assertEqual(
                check_drift(prev, DIFF_REPORT, [onesided_run], current_revision=REV_B)["status"],
                "incompatible",
            )

            nan_run = custom_run(
                "nan-svc",
                {
                    "pair": "pair-1",
                    "baseline": {
                        "device": None,
                        "dynamic_cpu_seconds": 10.0,
                        "service_dynamic_cpu_seconds": {"a": float("nan")},
                    },
                    "candidate": {
                        "device": None,
                        "dynamic_cpu_seconds": 13.85,
                        "service_dynamic_cpu_seconds": {"a": 12.0},
                    },
                    "change_percent": {"dynamic_cpu_seconds": 38.5},
                    "service_dynamic_cpu_change_percent": {"a": float("nan")},
                },
            )
            self.assertEqual(validate_held_out(profile, DIFF_REPORT, [nan_run])["status"], "failed")
            self.assertEqual(
                check_drift(prev, DIFF_REPORT, [nan_run], current_revision=REV_B)["status"],
                "incompatible",
            )

            # Every pair of sets overlaps, but no service is calibrated, affected and measured.
            disjoint_diff = {
                "reports": [
                    {
                        "pillar": "energy",
                        "baseline_revision": REV_A,
                        "source_revision": REV_B,
                        "route_inventory": DIFF_REPORT["reports"][0]["route_inventory"],
                        "results": [
                            {
                                "violations": [
                                    _finding("a", "GET", "/a/{id}", "extra", statements="+5000")
                                ]
                            }
                        ],
                    }
                ]
            }
            disjoint_run = _write_run(
                root,
                "disjoint",
                {"d": 5.0, "extra": 5.0},
                {"d": 7.5, "extra": 6.0},
                device=None,
                baseline_revision=REV_A,
                candidate_revision=REV_B,
            )
            self.assertEqual(
                validate_held_out(profile, disjoint_diff, [disjoint_run])["status"], "failed"
            )
            self.assertEqual(
                check_drift(prev, disjoint_diff, [disjoint_run], current_revision=REV_B)["status"],
                "incompatible",
            )

    def test_full_route_inventory_prevents_leakage_in_exercised_held_out_and_drift(self):
        spec_mix = {"requests": {"svc GET /items/special": 500}, "databases": {}}
        profiles_doc = {
            "schema_version": 1,
            "profiles": [
                {
                    "service": "svc",
                    "method": "GET",
                    "path": "/items/special",
                    "coverage_gaps": 0,
                    "demand": {
                        "svc": {
                            "requests": {"GET /items/special": "+1"},
                            "data_accesses": "+1",
                            "statements": "+10",
                        }
                    },
                },
                {
                    "service": "svc",
                    "method": "GET",
                    "path": "/items/{id}",
                    "coverage_gaps": 0,
                    "demand": {
                        "svc": {
                            "requests": {"GET /items/{id}": "+1"},
                            "data_accesses": "+1",
                            "statements": "+5",
                        }
                    },
                },
            ],
        }
        # Only /items/{id} changed in the diff, while full route_inventory preserves unchanged /items/special.
        leaky_diff = {
            "reports": [
                {
                    "pillar": "energy",
                    "baseline_revision": REV_A,
                    "source_revision": REV_B,
                    "route_inventory": [
                        ["svc", "GET", "/items/special"],
                        ["svc", "GET", "/items/{id}"],
                    ],
                    "results": [
                        {
                            "violations": [
                                _finding("svc", "GET", "/items/{id}", "svc", statements="+10")
                            ]
                        }
                    ],
                }
            ]
        }
        self.assertEqual(exercised(leaky_diff, spec_mix, 1.0), {})
        profile_stub = {
            "calibration_revision": REV_A,
            "provenance": {
                "application": "app",
                "deployment": "dep",
                "workload": "wl",
                "source_revision": REV_A,
            },
            "host": {"meter": "none", "scope": "cpu-only"},
            "n": 1.0,
            "unit_costs": {"cpu_seconds": CPU_WEIGHTS},
            "workload_mix": spec_mix,
            "route_inventory": [["svc", "GET", "/items/special"], ["svc", "GET", "/items/{id}"]],
            "baselines": {
                "total_dynamic_cpu_seconds": 50.0,
                "services": {"svc": {"dynamic_cpu_seconds": 50.0}},
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = _write_run(
                root,
                "r",
                {"svc": 50.0},
                {"svc": 55.0},
                device=None,
                baseline_revision=REV_A,
                candidate_revision=REV_B,
            )
            held = validate_held_out(profile_stub, leaky_diff, [run])
            self.assertEqual(held["status"], "failed")
            self.assertIn("no matched non-zero", held["reason"])
            drift = check_drift(profile_stub, leaky_diff, [run], current_revision=REV_B)
            self.assertEqual(drift["status"], "incompatible")

        # A saved route inventory prevents an unchanged literal route from being counted as template traffic.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            full_profiles = {
                "schema_version": 1,
                "profiles": [
                    {
                        "service": "svc",
                        "method": "GET",
                        "path": "/items/special",
                        "coverage_gaps": 0,
                        "demand": {
                            "svc": {
                                "requests": {"GET /items/special": "+1"},
                                "data_accesses": "+2",
                                "statements": "+30",
                            }
                        },
                    },
                    {
                        "service": "svc",
                        "method": "GET",
                        "path": "/items/{id}",
                        "coverage_gaps": 0,
                        "demand": {
                            "svc": {
                                "requests": {"GET /items/{id}": "+1"},
                                "data_accesses": "+1",
                                "statements": "+5",
                            }
                        },
                    },
                    {
                        "service": "svc2",
                        "method": "GET",
                        "path": "/other",
                        "coverage_gaps": 0,
                        "demand": {
                            "svc2": {
                                "requests": {"GET /other": "+1"},
                                "data_accesses": "+0",
                                "statements": "+10",
                            }
                        },
                    },
                ],
            }
            m1 = {"requests": {"svc GET /items/special": 100}, "databases": {"db": ["svc"]}}
            m2 = {
                "requests": {"svc GET /items/{id}": 80, "svc2 GET /other": 40},
                "databases": {"db": ["svc"]},
            }
            r1 = exercised_from_profiles(full_profiles, m1, 1.0)
            c1 = {s: sum(CPU_WEIGHTS[f] * r[f] for f in CPU_WEIGHTS) for s, r in r1.items()}
            p1 = _write_run(
                root,
                "snap1",
                c1,
                c1,
                device=None,
                baseline_revision=REV_A,
                candidate_revision=REV_A,
            )
            r2 = exercised_from_profiles(full_profiles, m2, 1.0)
            c2 = {s: sum(CPU_WEIGHTS[f] * r[f] for f in CPU_WEIGHTS) for s, r in r2.items()}
            p2 = _write_run(
                root,
                "snap2",
                c2,
                c2,
                device=None,
                baseline_revision=REV_A,
                candidate_revision=REV_A,
            )

            snap = calibrate_snapshot(
                full_profiles, m1, [p1], extra_cases=[(m2, [p2])], n=1.0, calibration_revision=REV_A
            )
            self.assertIn(["svc", "GET", "/items/special"], snap["route_inventory"])
            self.assertIn(["svc", "GET", "/items/{id}"], snap["route_inventory"])
            diff_without_inv = {
                "reports": [
                    {
                        "pillar": "energy",
                        "baseline_revision": REV_A,
                        "source_revision": REV_B,
                        "results": [
                            {
                                "violations": [
                                    _finding("svc", "GET", "/items/{id}", "svc", statements="+10")
                                ]
                            }
                        ],
                    }
                ]
            }
            leak_run = _write_run(
                root,
                "leak-run",
                c1,
                {s: v * 1.2 for s, v in c1.items()},
                device=None,
                baseline_revision=REV_A,
                candidate_revision=REV_B,
            )
            self.assertEqual(
                validate_held_out(snap, diff_without_inv, [leak_run])["status"], "failed"
            )
            self.assertEqual(
                check_drift(snap, diff_without_inv, [leak_run], current_revision=REV_B)["status"],
                "incompatible",
            )

            special_diff = {
                "reports": [
                    {
                        "pillar": "energy",
                        "baseline_revision": REV_A,
                        "source_revision": REV_B,
                        "results": [
                            {
                                "violations": [
                                    _finding(
                                        "svc", "GET", "/items/special", "svc", data_accesses="+1"
                                    )
                                ]
                            }
                        ],
                    }
                ]
            }
            # 100 * (0.02 svc + 0.03 db) = +5.0s on top of c1 (8.0 + 6.0 = 14.0s).
            match_cand = {"svc": c1["svc"] + 2.0, "db": c1["db"] + 3.0}
            match_run = _write_run(
                root,
                "match-run",
                c1,
                match_cand,
                device=None,
                baseline_revision=REV_A,
                candidate_revision=REV_B,
            )
            self.assertEqual(validate_held_out(snap, special_diff, [match_run])["status"], "passed")
            self.assertEqual(
                check_drift(snap, special_diff, [match_run], current_revision=REV_B)["status"], "ok"
            )

    def test_cli_snapshot_mode_requires_provenance_and_supports_held_out(self):
        rows = exercised_from_profiles(PROFILES_DOC, MIX, 2.0)
        cpu_vals = {s: sum(CPU_WEIGHTS[f] * r[f] for f in CPU_WEIGHTS) for s, r in rows.items()}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profiles_p = root / "profiles.json"
            mix_p = root / "mix.json"
            diff_p = root / "diff.json"
            out_p = root / "calibration-profile.json"
            md_p = root / "calibration-summary.md"
            profiles_p.write_text(json.dumps(PROFILES_DOC))
            mix_p.write_text(json.dumps(MIX))
            diff_p.write_text(json.dumps(DIFF_REPORT))
            run = _write_run(root, "run", cpu_vals, cpu_vals, device=None)
            held_delta = {"a": 3.0, "b": 1.8, "c": 3.0, "db": 3.0}
            held_run = _write_run(
                root,
                "held",
                cpu_vals,
                {s: cpu_vals.get(s, 1.0) + held_delta.get(s, 0.0) for s in cpu_vals},
                device=None,
            )

            bad = subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).with_name("calibrate.py")),
                    "--profiles",
                    str(profiles_p),
                    "--mix",
                    str(mix_p),
                    "--runs",
                    str(run),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(bad.returncode, 2)

            cmd = [
                sys.executable,
                str(Path(__file__).with_name("calibrate.py")),
                "--profiles",
                str(profiles_p),
                "--mix",
                str(mix_p),
                "--runs",
                str(run),
                "--n",
                "2",
                "--n-high",
                "8",
                "--application",
                "shop",
                "--deployment",
                "compose",
                "--workload",
                "mix-1",
                "--revision",
                REV_A,
                "--held-out-pair",
                str(diff_p),
                "--held-out-runs",
                str(held_run),
                "--output",
                str(out_p),
                "--markdown-summary",
                str(md_p),
            ]
            subprocess.run(cmd, check=True, capture_output=True, text=True)
            loaded = json.loads(out_p.read_text())
            md_text = md_p.read_text()
        self.assertEqual(loaded["n_range"], [2.0, 8.0])
        self.assertEqual(loaded["calibration_revision"], REV_A)
        self.assertEqual(loaded["provenance"]["application"], "shop")
        self.assertTrue(loaded["quality"]["held_out_validated"])
        self.assertIn("Calibration for `shop`", md_text)
        self.assertIn("| Held-out validation | Passed |", md_text)
        self.assertIn(
            "| Noise-based warning suppression | Eligible while profile is current |", md_text
        )
        self.assertIn("Cross-service HTTP requests", md_text)


if __name__ == "__main__":
    unittest.main()
