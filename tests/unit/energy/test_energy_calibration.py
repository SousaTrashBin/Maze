"""Calibrated static energy assessment, profile serialization, and 3-section reporting."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.communication.http import RestExtraction, RestOperation
from orchestrator.core.communication.operation_flow import FlowFacts
from orchestrator.core.discovery.services import Service
from orchestrator.core.energy.calibration import (
    WorkloadMix,
    assess_energy_deltas,
    load_calibration_profile,
    poly_extrema,
    resolve_mix_counts,
    serialize_profiles,
)
from orchestrator.core.energy.profile import Demand, OperationProfile, operation_profiles
from orchestrator.core.java.models import (
    JavaDataAccess,
    JavaEndpoint,
    JavaFacts,
    JavaLoopCall,
    JavaSourceMethod,
)
from orchestrator.core.results import Severity
from orchestrator.energy_analysis.analyzer import analyze_deltas
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.cli import main as cli_main
from orchestrator.pipeline.models import Pillar, PillarStatus
from orchestrator.pipeline.policy import DecisionPolicy
from orchestrator.pipeline.reporting import render_run, write_report
from orchestrator.reporting.terminal import TextReporter
from tests.support.environment import tool_environment
from tests.support.ingestion import captured_model
from tests.support.models import application_model
from tests.support.reports import reports as base_reports

NO_FAKE_JOULES_RE = (
    r"(?i)\b\d+(?:\.\d+)?\s*(?:J|kJ|mJ|W|kW|Wh|kWh|joules?|watts?)\b"
    r"|\benergy[\s_-]+(?:score|estimate|consumption|regression[\s_-]+threshold)\s*[:=]\s*\d"
)


def _sample_profile_dict(
    *,
    meter: str = "rapl",
    created_at: str | None = None,
    recalibration_needed: bool = False,
    held_out_validated: bool = True,
) -> dict:
    has_energy = meter != "none"
    return {
        "schema_version": 1,
        "created_at": created_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "max_age_days": 14,
        "calibration_revision": "rev1234",
        "host": {
            "meter": meter,
            "metric_basis": "cpu_seconds+rapl_joules" if has_energy else "cpu_seconds",
            "scope": "cpu-package+dram" if has_energy else "cpu-only",
            "energy_attribution_basis": "hardware_domain_attribution" if has_energy else None,
        },
        "n": 1.0,
        "n_range": [1.0, 10.0],
        "unit_costs": {
            "cpu_seconds": {
                "requests": 0.01,
                "data_accesses": 0.02,
                "statements": 0.001,
                "database": 0.03,
            },
            "dynamic_joules": {
                "requests": 0.2,
                "data_accesses": 0.4,
                "statements": 0.02,
                "database": 0.6,
            }
            if has_energy
            else None,
        },
        "joules_per_cpu_second": 20.0 if has_energy else None,
        "workload_mix": {
            "requests": {
                "a GET /hot": 600,
                "b GET /cold": 6,
                "c GET /gaps": 100,
            },
            "databases": {"mysql": ["a", "b", "c"]},
        },
        "baselines": {
            "total_dynamic_cpu_seconds": 100.0,
            "total_dynamic_joules": 2000.0 if has_energy else None,
            "services": {
                "a": {
                    "dynamic_cpu_seconds": 40.0,
                    "dynamic_joules": 800.0 if has_energy else None,
                    "noise_band_percent": 3.0,
                },
                "b": {
                    "dynamic_cpu_seconds": 30.0,
                    "dynamic_joules": 600.0 if has_energy else None,
                    "noise_band_percent": 4.0,
                },
                "c": {
                    "dynamic_cpu_seconds": 20.0,
                    "dynamic_joules": 400.0 if has_energy else None,
                    "noise_band_percent": 5.0,
                },
                "mysql": {
                    "dynamic_cpu_seconds": 10.0,
                    "dynamic_joules": 200.0 if has_energy else None,
                    "noise_band_percent": 3.0,
                },
            },
        },
        "quality": {
            "fit_mode": "snapshot",
            "points": 4,
            "spearman": 0.9,
            "direction_agreement": 1.0,
            "energy_qualified": has_energy,
            "held_out_validated": held_out_validated,
        },
        "drift": {
            "status": "drift_detected" if recalibration_needed else "ok",
            "predicted_cpu_change_percent": 10.0,
            "measured_cpu_change_percent": 30.0 if recalibration_needed else 11.0,
            "predicted_energy_change_percent": None,
            "measured_energy_change_percent": None,
            "tolerance_percent": 15.0,
            "recalibration_needed": recalibration_needed,
        },
        "provenance": {
            "application": "demo",
            "deployment": "default",
            "workload": "default",
            "workload_mix_sha256": "0" * 64,
            "source_revision": "rev1234",
        },
    }


def _method(
    service: str, cls: str, name: str, line: int, end: int, *, calls=(), loops=(), statements=1
):
    return JavaSourceMethod(
        f"{service}/{cls}.java",
        line,
        f"{service}.{cls}",
        name,
        0,
        None,
        end,
        calls,
        (),
        loops,
        statements,
    )


def _endpoint(service: str, cls: str, line: int, path: str, verb: str = "GET"):
    return JavaEndpoint(
        service, f"{service}/{cls}.java", line, (path,), False, False, methods=(verb,)
    )


class CalibrationUnitTests(unittest.TestCase):
    def test_load_profile_accepts_rapl_and_cpu_only_and_rejects_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for meter in ("rapl", "none"):
                path = root / f"{meter}.json"
                path.write_text(json.dumps(_sample_profile_dict(meter=meter)))
                profile = load_calibration_profile(path)
                self.assertEqual(profile.meter, meter)
                self.assertEqual((profile.energy_costs is not None), meter != "none")

            bad_cases = [
                ("bad-json", "{not json"),
                ("bad-version", json.dumps(_sample_profile_dict() | {"schema_version": 2})),
                ("bad-range", json.dumps(_sample_profile_dict() | {"n_range": [5.0, 1.0]})),
                ("bad-age", json.dumps(_sample_profile_dict() | {"max_age_days": 0})),
            ]
            bad_cost = _sample_profile_dict()
            bad_cost["unit_costs"]["cpu_seconds"]["requests"] = -1.0
            bad_cases.append(("negative-cost", json.dumps(bad_cost)))
            for label, content in bad_cases:
                with self.subTest(label=label):
                    bad_path = root / f"{label}.json"
                    bad_path.write_text(content)
                    with self.assertRaises(ValueError):
                        load_calibration_profile(bad_path)

    def test_serialize_profiles_round_trip(self):
        services = (Service("a", "a"), Service("b", "b"))
        methods = (
            _method("a", "Ctrl", "run", 1, 10, statements=3),
            _method("b", "Ctrl", "items", 1, 5, statements=2),
        )
        ops = (RestOperation("a", "b", "a/Ctrl.java", 4, "GET", "/items", column=5),)
        java = JavaFacts(
            source_methods=methods,
            loops=(JavaLoopCall("a", "a/Ctrl.java", 4, "get", 5),),
            data_access=(JavaDataAccess("a", "a/Ctrl.java", 3, 2, "repo", "a.Repo"),),
        )
        facts = FlowFacts(
            services,
            java,
            RestExtraction(ops),
            (_endpoint("a", "Ctrl", 1, "/hot"), _endpoint("b", "Ctrl", 1, "/items")),
        )
        doc = serialize_profiles(operation_profiles(facts))
        self.assertEqual(doc["schema_version"], 1)
        hot = next(p for p in doc["profiles"] if p["path"] == "/hot")
        self.assertEqual(hot["coverage_gaps"], 0)
        self.assertEqual(hot["demand"]["a"]["data_accesses"], "+1")
        self.assertEqual(hot["demand"]["b"]["requests"]["GET /items"], "+n")
        self.assertEqual(hot["demand"]["b"]["statements"], "+2n")

    def test_resolve_mix_counts_matches_any_verb_with_exact_verb_priority(self):
        entries = {
            ("customers", "ANY", "/owners"),
            ("customers", "ANY", "/owners/{ownerId}"),
            ("vets", "GET", "/vets"),
            ("vets", "ANY", "/vets"),
        }
        mix = WorkloadMix(
            requests={
                "customers GET /owners": 40,
                "customers POST /owners": 25,
                "customers PUT /owners/6": 15,
                "vets GET /vets": 60,
            },
            databases={},
        )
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

    def test_assessment_ranks_hot_vs_cold_loop_amplified_db_split_and_statuses(self):
        services = tuple(Service(s, s) for s in ("a", "b", "c", "d"))
        base_methods = (
            _method("a", "Ctrl", "hot", 1, 10, statements=5),
            _method("b", "Ctrl", "cold", 1, 10, statements=5),
            _method("c", "Ctrl", "gaps", 1, 10, statements=5),
            _method("d", "Ctrl", "unseen", 1, 10, statements=5),
        )
        cand_methods = (
            _method("a", "Ctrl", "hot", 1, 10, statements=5),
            _method("b", "Ctrl", "cold", 1, 10, statements=5),
            _method("c", "Ctrl", "gaps", 1, 10, statements=6),
            _method("d", "Ctrl", "unseen", 1, 10, statements=15),
        )
        base_facts = FlowFacts(
            services,
            JavaFacts(source_methods=base_methods),
            RestExtraction(()),
            (
                _endpoint("a", "Ctrl", 1, "/hot"),
                _endpoint("b", "Ctrl", 1, "/cold"),
                _endpoint("c", "Ctrl", 1, "/gaps"),
                _endpoint("d", "Ctrl", 1, "/unseen"),
            ),
        )
        # Each changed route exercises a different assessment outcome.
        cand_java = JavaFacts(
            source_methods=cand_methods,
            loops=(JavaLoopCall("a", "a/Ctrl.java", 4, "find", 9),),
            data_access=(
                JavaDataAccess("a", "a/Ctrl.java", 4, 9, "repo", "a.Repo"),
                JavaDataAccess("b", "b/Ctrl.java", 4, 9, "repo", "b.Repo"),
            ),
        )
        cand_ops = (RestOperation("c", None, "c/Ctrl.java", 6, "GET", "/unknown"),)
        cand_facts = FlowFacts(
            services, cand_java, RestExtraction(cand_ops), base_facts.provider_endpoints
        )

        with tempfile.TemporaryDirectory() as tmp:
            p_path = Path(tmp) / "profile.json"
            p_path.write_text(json.dumps(_sample_profile_dict()))
            profile = load_calibration_profile(p_path)
            old_ts = (datetime.now(UTC) - timedelta(days=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
            stale_path = Path(tmp) / "stale-profile.json"
            stale_path.write_text(
                json.dumps(_sample_profile_dict(created_at=old_ts, recalibration_needed=True))
            )
            stale_profile = load_calibration_profile(stale_path)

        before = operation_profiles(base_facts)
        after = operation_profiles(cand_facts)
        assessment = assess_energy_deltas(before, after, profile)

        self.assertFalse(assessment.stale)
        self.assertFalse(assessment.recalibration_needed)
        self.assertTrue(assessment.suppression_allowed)
        self.assertEqual(assessment.loop_amplified_count, 1)
        self.assertEqual(
            assessment.status_counts,
            {
                "calibrated": 1,
                "within_noise": 1,
                "uncalibrated": 1,
                "incomplete": 1,
                "unassessed": 0,
            },
        )
        # Hot endpoint a (+n data accesses at 600 reqs, n=1..10): 12s..120s over 40s = +30%..+300%
        svc_map = {row.service: row for row in assessment.services}
        self.assertEqual(svc_map["a"].status, "calibrated")
        self.assertEqual(svc_map["a"].severity, "high")
        self.assertTrue(svc_map["a"].loop_amplified)
        self.assertAlmostEqual(svc_map["a"].cpu_change_percent_range[0], 30.0)
        self.assertAlmostEqual(svc_map["a"].cpu_change_percent_range[1], 300.0)
        # DB container mysql gets app data accesses from both a (+n*600) and b (+6)
        self.assertEqual(svc_map["mysql"].role, "database")
        self.assertTrue(svc_map["mysql"].loop_amplified)
        self.assertAlmostEqual(svc_map["mysql"].cpu_change_percent_range[0], 181.8, places=1)
        self.assertEqual(svc_map["b"].status, "within_noise")
        self.assertEqual(svc_map["b"].severity, "info")
        self.assertEqual(svc_map["c"].status, "incomplete")
        self.assertEqual(svc_map["c"].coverage_gaps, 1)
        self.assertEqual(svc_map["d"].status, "uncalibrated")

        model = application_model(
            services=cand_facts.services,
            java=cand_facts.java,
            rest=cand_facts.rest,
            provider_endpoints=cand_facts.provider_endpoints,
            baseline_flow=base_facts,
        )
        result, _ = analyze_deltas(model, profile)
        by_svc = {v.presentation.identity[3]: v for v in result.violations if v.presentation}
        self.assertEqual(by_svc["a"].severity, Severity.WARNING)
        self.assertIn("[loop-amplified]", by_svc["a"].issue)
        self.assertEqual(by_svc["b"].severity, Severity.INFO)
        self.assertEqual(by_svc["c"].severity, Severity.WARNING)
        self.assertEqual(by_svc["d"].severity, Severity.WARNING)

        # Stale or drift-flagged profile keeps warnings and logs diagnostics.
        stale_assessment = assess_energy_deltas(before, after, stale_profile)
        self.assertTrue(stale_assessment.stale)
        self.assertTrue(stale_assessment.recalibration_needed)
        self.assertFalse(stale_assessment.suppression_allowed)
        stale_result, _ = analyze_deltas(model, stale_profile)
        stale_by_svc = {
            v.presentation.identity[3]: v for v in stale_result.violations if v.presentation
        }
        self.assertEqual(stale_by_svc["b"].severity, Severity.WARNING)
        self.assertTrue(any("exceeds max_age_days" in note for note in stale_result.notes))
        self.assertTrue(any("recalibration_needed" in note for note in stale_result.notes))

    def test_load_profile_rejects_all_zero_costs_and_empty_fit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            zero_cpu = _sample_profile_dict()
            zero_cpu["unit_costs"]["cpu_seconds"] = {
                "requests": 0.0,
                "data_accesses": 0.0,
                "statements": 0.0,
                "database": 0.0,
            }
            zero_energy = _sample_profile_dict()
            zero_energy["unit_costs"]["dynamic_joules"] = {
                "requests": 0.0,
                "data_accesses": 0.0,
                "statements": 0.0,
                "database": 0.0,
            }
            empty_fit = _sample_profile_dict()
            empty_fit["quality"]["points"] = 0
            for label, payload in (
                ("zero-cpu", zero_cpu),
                ("zero-energy", zero_energy),
                ("empty-fit", empty_fit),
            ):
                with self.subTest(label=label):
                    path = root / f"{label}.json"
                    path.write_text(json.dumps(payload))
                    with self.assertRaises(ValueError):
                        load_calibration_profile(path)

    def _cold_change_model(self):
        services = (Service("b", "b"),)
        base_facts = FlowFacts(
            services,
            JavaFacts(source_methods=(_method("b", "Ctrl", "cold", 1, 10, statements=5),)),
            RestExtraction(()),
            (_endpoint("b", "Ctrl", 1, "/cold"),),
        )
        cand_facts = FlowFacts(
            services,
            JavaFacts(
                source_methods=(_method("b", "Ctrl", "cold", 1, 10, statements=5),),
                data_access=(JavaDataAccess("b", "b/Ctrl.java", 4, 9, "repo", "b.Repo"),),
            ),
            RestExtraction(()),
            (_endpoint("b", "Ctrl", 1, "/cold"),),
        )
        model = application_model(
            services=cand_facts.services,
            java=cand_facts.java,
            rest=cand_facts.rest,
            provider_endpoints=cand_facts.provider_endpoints,
            baseline_flow=base_facts,
        )
        return operation_profiles(base_facts), operation_profiles(cand_facts), model

    def test_ambiguous_calibration_route_keeps_structural_findings(self):
        before, after, model = self._cold_change_model()
        # A workload path with an unknown segment ties these two route templates.
        sample = next(iter(before.values()))
        for path in ("/{first}", "/{second}"):
            key = (sample.service, sample.method, path)
            before[key] = replace(sample, path=path)
            after[key] = before[key]
        doc = _sample_profile_dict()
        doc["workload_mix"] = {"requests": {f"{sample.method} /*": 100}, "databases": {}}
        with tempfile.TemporaryDirectory() as tmp:
            profile_path = Path(tmp) / "ambiguous.json"
            profile_path.write_text(json.dumps(doc))
            profile = load_calibration_profile(profile_path)
        with patch(
            "orchestrator.energy_analysis.analyzer.operation_profiles", side_effect=[before, after]
        ):
            result, assessment = analyze_deltas(model, profile)
        self.assertIsNone(assessment)
        self.assertTrue(result.violations)
        self.assertIn("ambiguous route matches", " ".join(result.notes))

    def test_unvalidated_profile_never_suppresses_warnings(self):
        before, after, model = self._cold_change_model()
        with tempfile.TemporaryDirectory() as tmp:
            p_path = Path(tmp) / "unvalidated.json"
            p_path.write_text(json.dumps(_sample_profile_dict(held_out_validated=False)))
            profile = load_calibration_profile(p_path)
        assessment = assess_energy_deltas(before, after, profile)
        self.assertFalse(assessment.held_out_validated)
        self.assertFalse(assessment.suppression_allowed)
        svc_map = {row.service: row for row in assessment.services}
        self.assertNotEqual(svc_map["b"].status, "within_noise")
        result, _ = analyze_deltas(model, profile)
        by_svc = {v.presentation.identity[3]: v for v in result.violations if v.presentation}
        self.assertEqual(by_svc["b"].severity, Severity.WARNING)
        self.assertTrue(any("held-out" in note for note in result.notes))

    def test_zero_unit_cost_feature_is_uncalibrated_never_zero_percent(self):
        before, after, model = self._cold_change_model()
        doc = _sample_profile_dict(held_out_validated=True)
        doc["unit_costs"]["cpu_seconds"]["data_accesses"] = 0.0
        doc["unit_costs"]["dynamic_joules"]["data_accesses"] = 0.0
        with tempfile.TemporaryDirectory() as tmp:
            p_path = Path(tmp) / "zero-da.json"
            p_path.write_text(json.dumps(doc))
            profile = load_calibration_profile(p_path)
        assessment = assess_energy_deltas(before, after, profile)
        svc_map = {row.service: row for row in assessment.services}
        self.assertEqual(svc_map["b"].status, "uncalibrated")
        self.assertIsNone(svc_map["b"].cpu_change_percent_range)
        self.assertIsNone(svc_map["b"].energy_change_percent_range)
        cold_ep = next(ep for ep in assessment.endpoints if ep.path == "/cold")
        self.assertEqual(cold_ep.status, "uncalibrated")
        self.assertIsNone(cold_ep.estimated_cpu_change_percent_range)
        self.assertIsNone(cold_ep.estimated_energy_change_percent_range)
        self.assertIsNone(assessment.overall_cpu_change_percent_range)
        result, _ = analyze_deltas(model, profile)
        by_svc = {v.presentation.identity[3]: v for v in result.violations if v.presentation}
        self.assertEqual(by_svc["b"].severity, Severity.WARNING)

    def test_polynomial_extrema_captures_interior_peak(self):
        entry = ("a", "GET", "/hot")
        before = {
            entry: OperationProfile("a", "GET", "/hot", "a/Ctrl.java", 1, {"a": Demand()}, ())
        }
        after = {
            entry: OperationProfile(
                "a",
                "GET",
                "/hot",
                "a/Ctrl.java",
                1,
                {"a": Demand(data_accesses=Counter({1: 10, 2: -1}))},
                (),
            )
        }
        doc = _sample_profile_dict(meter="none", held_out_validated=True)
        doc["unit_costs"]["cpu_seconds"] = {
            "requests": 0.01,
            "data_accesses": 0.006,
            "statements": 0.001,
            "database": 0.001,
        }
        doc["workload_mix"] = {"requests": {"a GET /hot": 100}, "databases": {}}
        doc["baselines"] = {
            "total_dynamic_cpu_seconds": 40.0,
            "total_dynamic_joules": None,
            "services": {
                "a": {
                    "dynamic_cpu_seconds": 40.0,
                    "dynamic_joules": None,
                    "noise_band_percent": 3.0,
                }
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            p_path = Path(tmp) / "poly.json"
            p_path.write_text(json.dumps(doc))
            profile = load_calibration_profile(p_path)
        assessment = assess_energy_deltas(before, after, profile)
        svc_a = next(row for row in assessment.services if row.service == "a")
        self.assertAlmostEqual(svc_a.cpu_change_percent_range[0], 0.0)
        self.assertAlmostEqual(svc_a.cpu_change_percent_range[1], 37.5)
        self.assertAlmostEqual(assessment.overall_cpu_change_percent_range[0], 0.0)
        self.assertAlmostEqual(assessment.overall_cpu_change_percent_range[1], 37.5)

    def test_polynomial_extrema_handles_cubic_and_quartic(self):
        # -n^3 + 12n^2 - 21n has derivative zeros at n=1 and n=7 (interior max = +98 on [1, 10]).
        cubic = {3: -1.0, 2: 12.0, 1: -21.0}
        c_lo, c_hi = poly_extrema(cubic, 1.0, 10.0)
        self.assertAlmostEqual(c_lo, -10.0)
        self.assertAlmostEqual(c_hi, 98.0)

        # Quartic n^4 - 18n^2 + 32 has interior minimum -49 at n=3 on [0.5, 5.0] and max 207 at n=5.
        quartic = {4: 1.0, 2: -18.0, 0: 32.0}
        q_lo, q_hi = poly_extrema(quartic, 0.5, 5.0)
        self.assertAlmostEqual(q_lo, -49.0)
        self.assertAlmostEqual(q_hi, 207.0)

        entry = ("a", "GET", "/hot")
        before = {
            entry: OperationProfile("a", "GET", "/hot", "a/Ctrl.java", 1, {"a": Demand()}, ())
        }
        after = {
            entry: OperationProfile(
                "a",
                "GET",
                "/hot",
                "a/Ctrl.java",
                1,
                {"a": Demand(data_accesses=Counter({3: -1, 2: 12, 1: -21}))},
                (),
            )
        }
        doc = _sample_profile_dict(meter="none", held_out_validated=True)
        doc["unit_costs"]["cpu_seconds"] = {
            "requests": 0.01,
            "data_accesses": 0.01,
            "statements": 0.001,
            "database": 0.001,
        }
        doc["workload_mix"] = {"requests": {"a GET /hot": 100}, "databases": {}}
        doc["baselines"] = {
            "total_dynamic_cpu_seconds": 100.0,
            "total_dynamic_joules": None,
            "services": {
                "a": {
                    "dynamic_cpu_seconds": 100.0,
                    "dynamic_joules": None,
                    "noise_band_percent": 3.0,
                }
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            p_path = Path(tmp) / "cubic.json"
            p_path.write_text(json.dumps(doc))
            profile = load_calibration_profile(p_path)
        assessment = assess_energy_deltas(before, after, profile)
        svc_a = next(row for row in assessment.services if row.service == "a")
        self.assertAlmostEqual(svc_a.cpu_change_percent_range[0], -10.0)
        self.assertAlmostEqual(svc_a.cpu_change_percent_range[1], 98.0)

    def test_canonical_route_resolution_avoids_double_counting(self):
        special = ("a", "GET", "/items/special")
        param = ("a", "GET", "/items/{id}")
        before = {
            special: OperationProfile(
                "a", "GET", "/items/special", "a/Ctrl.java", 1, {"a": Demand()}, ()
            ),
            param: OperationProfile(
                "a", "GET", "/items/{id}", "a/Ctrl.java", 10, {"a": Demand()}, ()
            ),
        }
        after = {
            special: OperationProfile(
                "a", "GET", "/items/special", "a/Ctrl.java", 1, {"a": Demand()}, ()
            ),
            param: OperationProfile(
                "a",
                "GET",
                "/items/{id}",
                "a/Ctrl.java",
                10,
                {"a": Demand(work=Counter({0: 1}))},
                (),
            ),
        }
        doc = _sample_profile_dict(meter="none", held_out_validated=True)
        doc["workload_mix"] = {"requests": {"a GET /items/special": 500}, "databases": {}}
        with tempfile.TemporaryDirectory() as tmp:
            p_path = Path(tmp) / "canonical.json"
            p_path.write_text(json.dumps(doc))
            profile = load_calibration_profile(p_path)
        assessment = assess_energy_deltas(before, after, profile)
        param_ep = next(ep for ep in assessment.endpoints if ep.path == "/items/{id}")
        self.assertEqual(param_ep.mix_requests, 0)
        self.assertEqual(param_ep.status, "uncalibrated")
        self.assertIsNone(assessment.overall_cpu_change_percent_range)

    def test_unmatched_positive_traffic_is_reported_as_partial(self):
        baseline = OperationProfile("a", "GET", "/hot", "a/Ctrl.java", 1, {"a": Demand()}, ())
        candidate = replace(baseline, demand={"a": Demand(work=Counter({0: 1}))})
        doc = _sample_profile_dict()
        doc["workload_mix"] = {
            "requests": {"a GET /hot": 600, "a GET /missing": 17, "a POST /unused": 0},
            "databases": {},
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "profile.json"
            path.write_text(json.dumps(doc))
            profile = load_calibration_profile(path)
            before, after = {baseline.entry: baseline}, {candidate.entry: candidate}
            assessment = assess_energy_deltas(before, after, profile)
            self.assertTrue(assessment.partial_assessment)
            self.assertEqual(assessment.overall_cpu_change_percent_range, (0.6, 0.6))
            payload = assessment.to_dict()
            self.assertEqual(payload["overall"]["unmatched_mix_requests"], 17)
            logical, security, energy = base_reports()
            energy = replace(energy, status=PillarStatus.PASSED, metrics=payload, reason=None)
            pillars = (logical, security, energy)
            out_dir = root / "reports"
            write_report(pillars, DecisionPolicy().evaluate(pillars), out_dir, target_name="mix")
            for name in ("report.txt", "summary.md"):
                with self.subTest(report=name):
                    report = (out_dir / name).read_text()
                    self.assertIn("Unmatched workload mix: 17 requests", report)
                    self.assertIn("This estimate covers only the routes MAZE could assess.", report)

            matched_profile = replace(
                profile, workload_mix=WorkloadMix({"a GET /hot": 600, "a POST /unused": 0}, {})
            )
            self.assertFalse(
                assess_energy_deltas(before, after, matched_profile).partial_assessment
            )

    def test_cpu_improvement_has_info_severity_despite_structural_growth(self):
        baseline = OperationProfile(
            "a", "GET", "/hot", "a/Ctrl.java", 1, {"a": Demand(data_accesses=Counter({0: 1}))}, ()
        )
        candidate = replace(baseline, demand={"a": Demand(work=Counter({0: 1}))})
        doc = _sample_profile_dict()
        doc["workload_mix"] = {"requests": {"a GET /hot": 600}, "databases": {}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profile.json"
            path.write_text(json.dumps(doc))
            profile = load_calibration_profile(path)
        assessment = assess_energy_deltas(
            {baseline.entry: baseline}, {candidate.entry: candidate}, profile
        )
        service = assessment.services[0]
        self.assertAlmostEqual(service.cpu_change_percent_range[1], -28.5)
        self.assertEqual(service.severity, "info")
        self.assertEqual(assessment.endpoints[0].severity, "info")

    def test_weighted_cpu_growth_is_high_despite_structural_decline(self):
        hot = OperationProfile("a", "GET", "/hot", "a/Ctrl.java", 1, {"a": Demand()}, ())
        cold = replace(hot, path="/cold", demand={"a": Demand(work=Counter({0: 20}))})
        doc = _sample_profile_dict()
        doc["workload_mix"] = {"requests": {"a GET /hot": 600, "a GET /cold": 6}, "databases": {}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profile.json"
            path.write_text(json.dumps(doc))
            profile = load_calibration_profile(path)
        assessment = assess_energy_deltas(
            {hot.entry: hot, cold.entry: cold},
            {
                hot.entry: replace(hot, demand={"a": Demand(work=Counter({0: 10}))}),
                cold.entry: replace(cold, demand={"a": Demand()}),
            },
            profile,
        )
        service = assessment.services[0]
        self.assertEqual(service.structural_deltas, {"statements": "-10"})
        self.assertAlmostEqual(service.cpu_change_percent_range[1], 14.7)
        self.assertEqual(service.severity, "high")

    def test_unchecked_drift_is_labelled_in_human_reports(self):
        doc = _sample_profile_dict()
        doc["drift"].update(status="unchecked", reason="No baseline measurement")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "profile.json"
            path.write_text(json.dumps(doc))
            assessment = assess_energy_deltas({}, {}, load_calibration_profile(path))
            logical, security, energy = base_reports()
            energy = replace(
                energy, status=PillarStatus.PASSED, metrics=assessment.to_dict(), reason=None
            )
            pillars = (logical, security, energy)
            out_dir = root / "reports"
            write_report(pillars, DecisionPolicy().evaluate(pillars), out_dir, target_name="drift")
            for name in ("report.txt", "summary.md"):
                with self.subTest(report=name):
                    self.assertIn("Drift check (Not checked)", (out_dir / name).read_text())

    def test_added_removed_routes_reported_unassessed_and_overall_scoped(self):
        before = {
            ("a", "GET", "/hot"): OperationProfile(
                "a", "GET", "/hot", "a/Ctrl.java", 1, {"a": Demand()}, ()
            ),
            ("a", "GET", "/legacy"): OperationProfile(
                "a", "GET", "/legacy", "a/Ctrl.java", 10, {"a": Demand()}, ()
            ),
        }
        after = {
            ("a", "GET", "/hot"): OperationProfile(
                "a",
                "GET",
                "/hot",
                "a/Ctrl.java",
                1,
                {"a": Demand(work=Counter({0: 1}))},
                (),
            ),
            ("a", "GET", "/new"): OperationProfile(
                "a", "GET", "/new", "a/Ctrl.java", 20, {"a": Demand(work=Counter({0: 5}))}, ()
            ),
        }
        doc = _sample_profile_dict(meter="rapl", held_out_validated=True)
        doc["workload_mix"] = {"requests": {"a GET /hot": 600}, "databases": {}}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p_path = root / "scoped.json"
            p_path.write_text(json.dumps(doc))
            profile = load_calibration_profile(p_path)
            assessment = assess_energy_deltas(before, after, profile)
            self.assertEqual(assessment.status_counts["unassessed"], 2)
            self.assertEqual(assessment.added_endpoints, 1)
            self.assertEqual(assessment.removed_endpoints, 1)
            self.assertTrue(assessment.partial_assessment)
            payload = assessment.to_dict()
            self.assertEqual(payload["overall"]["scope"], "covered_traffic_only")
            unassessed = {
                (ep.method, ep.path) for ep in assessment.endpoints if ep.status == "unassessed"
            }
            self.assertEqual(unassessed, {("GET", "/legacy"), ("GET", "/new")})

            logical, security, energy = base_reports()
            energy = replace(energy, status=PillarStatus.PASSED, metrics=payload, reason=None)
            pillars = (logical, security, energy)
            decision = DecisionPolicy().evaluate(pillars)
            out_dir = root / "reports"
            write_report(pillars, decision, out_dir, target_name="scoped-fixture")
            markdown = (out_dir / "summary.md").read_text()
            stream = StringIO()
            render_run(
                pillars,
                decision,
                reporter=TextReporter(use_color=False),
                stream=stream,
                policy_mode="enforce",
                output=out_dir,
                target_name="scoped-fixture",
            )
            text = stream.getvalue()
        self.assertIn("benchmark traffic mix", text)
        self.assertIn("added/removed", text.lower())
        self.assertIn("Route exists only in", text)
        self.assertIn("benchmark traffic mix", markdown)
        self.assertIn("added/removed", markdown.lower())
        self.assertIn("Route exists only in", markdown)

    def test_cpu_only_suppression_checks_databases_and_labels_rapl_attribution(self):
        before, after, model = self._cold_change_model()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Case A: App CPU (+0.3%) < 4% band, but DB CPU (+18%) > 3% DB band -> stay WARNING.
            db_hot = _sample_profile_dict(meter="rapl", held_out_validated=True)
            db_hot["baselines"]["services"]["b"]["dynamic_cpu_seconds"] = 40.0
            db_hot["baselines"]["services"]["mysql"]["dynamic_cpu_seconds"] = 1.0
            p_hot = root / "db-hot.json"
            p_hot.write_text(json.dumps(db_hot))
            prof_hot = load_calibration_profile(p_hot)
            ass_hot = assess_energy_deltas(before, after, prof_hot)
            res_hot, _ = analyze_deltas(model, prof_hot)
            self.assertNotEqual(ass_hot.key_statuses[("b", "GET", "/cold", "b")][0], "within_noise")
            self.assertEqual(res_hot.violations[0].severity, Severity.WARNING)

            # Case B: Both app (+0.3%) and DB (+0.45%) stay below 3% CPU bands while energy % is high.
            energy_high = _sample_profile_dict(meter="rapl", held_out_validated=True)
            energy_high["baselines"]["services"]["b"]["dynamic_cpu_seconds"] = 40.0
            energy_high["baselines"]["services"]["mysql"]["dynamic_cpu_seconds"] = 40.0
            energy_high["baselines"]["services"]["b"]["dynamic_joules"] = 10.0
            energy_high["baselines"]["services"]["mysql"]["dynamic_joules"] = 10.0
            p_e = root / "energy-high.json"
            p_e.write_text(json.dumps(energy_high))
            prof_e = load_calibration_profile(p_e)
            ass_e = assess_energy_deltas(before, after, prof_e)
            res_e, _ = analyze_deltas(model, prof_e)
            self.assertEqual(
                ass_e.key_statuses[("b", "GET", "/cold", "b")], ("within_noise", "info")
            )
            self.assertEqual(res_e.violations[0].severity, Severity.INFO)

            logical, security, energy = base_reports()
            energy = replace(
                energy, status=PillarStatus.PASSED, metrics=ass_e.to_dict(), reason=None
            )
            pillars = (logical, security, energy)
            decision = DecisionPolicy().evaluate(pillars)
            out_dir = root / "reports"
            write_report(pillars, decision, out_dir, target_name="attr-fixture")
            markdown = (out_dir / "summary.md").read_text()
        self.assertIn("Estimated energy change", markdown)
        self.assertIn("hardware-domain RAPL", markdown)
        self.assertNotRegex(markdown, NO_FAKE_JOULES_RE)


class CalibratedPipelineReportingTests(unittest.IsolatedAsyncioTestCase):
    async def test_calibrated_pipeline_renders_three_sections_without_fake_joules(self):
        fixtures = Path(__file__).resolve().parents[2] / "fixtures/energy"
        with patch.dict(os.environ, tool_environment()):
            model = await captured_model(fixtures / "candidate", fixtures / "baseline")

        profile_doc = _sample_profile_dict(meter="rapl")
        profile_doc["workload_mix"] = {
            "requests": {"orders GET /orders": 500, "stock GET /stock/items": 100},
            "databases": {"mysql": ["orders", "stock"]},
        }
        profile_doc["baselines"]["services"] = {
            "orders": {
                "dynamic_cpu_seconds": 10.0,
                "dynamic_joules": 200.0,
                "noise_band_percent": 2.0,
            },
            "stock": {
                "dynamic_cpu_seconds": 10.0,
                "dynamic_joules": 200.0,
                "noise_band_percent": 2.0,
            },
            "mysql": {
                "dynamic_cpu_seconds": 10.0,
                "dynamic_joules": 200.0,
                "noise_band_percent": 2.0,
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p_path = root / "calibration-profile.json"
            p_path.write_text(json.dumps(profile_doc))
            calibration = load_calibration_profile(p_path)
            energy_report = await analyze(model, Pillar.ENERGY, energy_calibration=calibration)
            self.assertIs(energy_report.status, PillarStatus.PASSED)
            self.assertIsNotNone(energy_report.metrics)
            self.assertEqual(energy_report.to_dict()["metrics"]["schema_version"], 1)
            energy_dict = energy_report.to_dict()
            self.assertEqual(energy_dict["baseline_revision"], model.baseline_revision)
            self.assertEqual(
                energy_dict["route_inventory"],
                [["orders", "GET", "/orders"], ["stock", "GET", "/stock/items"]],
            )
            uncalibrated = await analyze(model, Pillar.ENERGY)
            self.assertEqual(uncalibrated.to_dict()["baseline_revision"], model.baseline_revision)
            self.assertEqual(
                uncalibrated.to_dict()["route_inventory"], energy_dict["route_inventory"]
            )

            logical = base_reports()[0]
            security = base_reports()[1]
            pillars = (
                replace(
                    logical,
                    source_fingerprint=energy_report.source_fingerprint,
                    rule_fingerprint=energy_report.rule_fingerprint,
                    baseline_fingerprint=energy_report.baseline_fingerprint,
                    baseline_revision=energy_report.baseline_revision,
                    source_revision=energy_report.source_revision,
                ),
                replace(
                    security,
                    source_fingerprint=energy_report.source_fingerprint,
                    rule_fingerprint=energy_report.rule_fingerprint,
                    baseline_fingerprint=energy_report.baseline_fingerprint,
                    baseline_revision=energy_report.baseline_revision,
                    source_revision=energy_report.source_revision,
                ),
                energy_report,
            )
            decision = DecisionPolicy().evaluate(pillars)
            self.assertTrue(decision.allowed)

            out_dir = root / "reports"
            write_report(pillars, decision, out_dir, target_name="energy-fixture")
            payload = (out_dir / "report.json").read_text()
            text = (out_dir / "report.txt").read_text()
            markdown = (out_dir / "summary.md").read_text()

        self.assertIn("### Changes in work per request", markdown)
        self.assertIn("### Estimated CPU and energy impact", markdown)
        self.assertIn("### Calibration and route coverage", markdown)
        self.assertIn("Changes in work per request", text)
        self.assertIn("Estimated CPU and energy impact", text)
        self.assertIn("Calibration and route coverage", text)
        self.assertIn("benchmark traffic mix", text)
        self.assertIn("benchmark traffic mix", markdown)
        self.assertIn("Estimated energy change", markdown)
        self.assertIn("CPU seconds + hardware power attribution", markdown)
        self.assertIn("code statements", markdown)
        self.assertIn("mysql", markdown)
        self.assertNotRegex(payload + text + markdown, NO_FAKE_JOULES_RE)

    async def test_cpu_only_report_omits_energy_column_and_distinguishes_zero_cost(self):
        fixtures = Path(__file__).resolve().parents[2] / "fixtures/energy"
        with patch.dict(os.environ, tool_environment()):
            model = await captured_model(fixtures / "candidate", fixtures / "baseline")

        profile_doc = _sample_profile_dict(meter="none")
        profile_doc["unit_costs"]["cpu_seconds"]["data_accesses"] = 0.0
        profile_doc["workload_mix"] = {
            "requests": {"orders GET /orders": 500, "stock GET /stock/items": 100},
            "databases": {"mysql": ["orders", "stock"]},
        }
        profile_doc["baselines"]["services"] = {
            "orders": {
                "dynamic_cpu_seconds": 5.0,
                "dynamic_joules": None,
                "noise_band_percent": 3.0,
            },
            "stock": {
                "dynamic_cpu_seconds": 3.0,
                "dynamic_joules": None,
                "noise_band_percent": 3.0,
            },
            "mysql": {
                "dynamic_cpu_seconds": 2.0,
                "dynamic_joules": None,
                "noise_band_percent": 3.0,
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p_path = root / "cpu-only.json"
            p_path.write_text(json.dumps(profile_doc))
            calibration = load_calibration_profile(p_path)
            energy_report = await analyze(model, Pillar.ENERGY, energy_calibration=calibration)
            self.assertIsNotNone(energy_report.metrics)
            logical, security, _ = base_reports()
            pillars = (
                replace(
                    logical,
                    source_fingerprint=energy_report.source_fingerprint,
                    rule_fingerprint=energy_report.rule_fingerprint,
                    baseline_fingerprint=energy_report.baseline_fingerprint,
                    baseline_revision=energy_report.baseline_revision,
                    source_revision=energy_report.source_revision,
                ),
                replace(
                    security,
                    source_fingerprint=energy_report.source_fingerprint,
                    rule_fingerprint=energy_report.rule_fingerprint,
                    baseline_fingerprint=energy_report.baseline_fingerprint,
                    baseline_revision=energy_report.baseline_revision,
                    source_revision=energy_report.source_revision,
                ),
                energy_report,
            )
            out_dir = root / "reports"
            write_report(
                pillars, DecisionPolicy().evaluate(pillars), out_dir, target_name="cpu-only"
            )
            markdown = (out_dir / "summary.md").read_text()
            text = (out_dir / "report.txt").read_text()
        self.assertIn("CPU seconds only (no power meter)", markdown)
        self.assertNotIn("Estimated energy change", markdown)
        self.assertIn("Uncalibrated (zero fitted weight)", markdown)
        self.assertNotIn("Uncalibrated (not in perf mix)", markdown)
        self.assertNotRegex(text + markdown, NO_FAKE_JOULES_RE)


class CliCalibrationFallbackTests(unittest.TestCase):
    def test_cli_graceful_fallback_on_malformed_zero_and_incompatible_profiles(self):
        fixtures = Path(__file__).resolve().parents[2] / "fixtures/energy"
        zero_doc = _sample_profile_dict()
        zero_doc["unit_costs"]["cpu_seconds"] = {
            "requests": 0.0,
            "data_accesses": 0.0,
            "statements": 0.0,
            "database": 0.0,
        }
        wrong_app_doc = _sample_profile_dict()
        wrong_app_doc["provenance"]["application"] = "unrelated-app"
        wrong_app_doc["workload_mix"] = {
            "requests": {"unrelated GET /ping": 100},
            "databases": {},
        }
        wrong_app_doc["baselines"]["services"] = {
            "unrelated": {
                "dynamic_cpu_seconds": 10.0,
                "dynamic_joules": 200.0,
                "noise_band_percent": 3.0,
            }
        }
        cases = [
            ("malformed", "{not json"),
            ("all-zero", json.dumps(zero_doc)),
            ("wrong-app", json.dumps(wrong_app_doc)),
        ]
        for label, content in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                prof = root / f"{label}.json"
                prof.write_text(content)
                out_dir = root / "reports"
                with patch.dict(os.environ, tool_environment()):
                    rc = cli_main(
                        [
                            "run",
                            "--target",
                            str(fixtures / "candidate"),
                            "--baseline",
                            str(fixtures / "baseline"),
                            "--output",
                            str(out_dir),
                            "--energy-calibration",
                            str(prof),
                            "--no-color",
                        ]
                    )
                self.assertEqual(rc, 0)
                report_json = json.loads((out_dir / "report.json").read_text())
                energy = next(r for r in report_json["reports"] if r["pillar"] == "energy")
                self.assertIsNone(energy["metrics"])
                self.assertEqual(energy["status"], "INCOMPLETE")
                self.assertTrue(energy["reason"])
                violations = [v for res in energy["results"] for v in res["violations"]]
                self.assertTrue(violations)
                text = " ".join((out_dir / "report.txt").read_text().split())
                markdown = (out_dir / "summary.md").read_text()
                self.assertIn(energy["reason"], text)
                self.assertIn("Energy note:", markdown)


if __name__ == "__main__":
    unittest.main()
