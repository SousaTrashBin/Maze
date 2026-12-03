import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from report import report

PWH_PER_JOULE = 1 / 0.0000000036


def write_cpu(path, values):
    path.write_text(
        "".join(f"{service}\tid-{service}\t{int(micros)}\n" for service, micros in values.items())
    )


def write_rapl(path, energy, seconds, start=10**6, limit=262_143_328_850):
    """One package zone; start near the limit to exercise a counter wrap."""
    path.write_text(
        json.dumps(
            {
                "backend": "linux-rapl",
                "scope": "cpu-package",
                "device": "host:1",
                "before_uj": [start],
                "after_uj": [(start + round(energy * 1e6)) % limit],
                "max_uj": [limit],
                "elapsed_seconds": seconds,
            }
        )
    )


def write_leg(path, load, idle, seconds=100, joules=None, idle_watts=None):
    """load/idle: CPU seconds per service over the workload and the same-length idle window."""
    path.mkdir(parents=True)
    start = {service: 1_000_000 for service in load}
    middle = {service: start[service] + load[service] * 1e6 for service in load}
    write_cpu(path / "cpu-workload-before.tsv", start)
    write_cpu(path / "cpu-workload-after.tsv", middle)
    write_cpu(
        path / "cpu-idle-after.tsv",
        {service: middle[service] + idle[service] * 1e6 for service in load},
    )
    for name in ("workload", "idle"):
        (path / f"{name}.json").write_text(json.dumps({"seconds": seconds, "exit_code": 0}))
    if joules is not None:
        for name, energy in (("workload", joules), ("idle", idle_watts * seconds)):
            (path / f"{name}-meter.json").write_text(
                json.dumps(
                    {
                        "backend": "windows-emi",
                        "scope": "cpu-package",
                        "channel": "RAPL_Package0_PKG",
                        "device": "cpu0",
                        "before_pwh": 10**15,
                        "after_pwh": 10**15 + round(energy * PWH_PER_JOULE),
                        "before_ticks": 0,
                        "after_ticks": seconds * 10_000_000,
                        "elapsed_seconds": seconds,
                    }
                )
            )


class ReportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.evidence = Path(directory.name)

    def pair(self, number, base, cand, **meter):
        write_leg(self.evidence / f"pair-{number}" / "baseline", *base, **meter.get("baseline", {}))
        write_leg(
            self.evidence / f"pair-{number}" / "candidate", *cand, **meter.get("candidate", {})
        )

    def test_subtracts_idle_cpu_and_energy_and_attributes_by_dynamic_cpu(self):
        idle = {"api": 1, "db": 1}
        self.pair(
            1,
            ({"api": 9, "db": 5}, idle),
            ({"api": 13, "db": 5}, idle),
            baseline={"joules": 1000, "idle_watts": 8},
            candidate={"joules": 1040, "idle_watts": 8},
        )
        result = report(self.evidence, 5)
        baseline = result["pairs"][0]["baseline"]
        self.assertEqual(baseline["service_dynamic_cpu_seconds"], {"api": 8, "db": 4})
        self.assertAlmostEqual(baseline["dynamic_joules"], 200)
        self.assertAlmostEqual(baseline["service_dynamic_joules"]["api"], 200 * 8 / 12)
        change = result["median_change_percent"]
        self.assertAlmostEqual(change["joules"], 4)
        self.assertAlmostEqual(change["dynamic_joules"], 20)
        self.assertAlmostEqual(change["dynamic_cpu_seconds"], 100 * 4 / 12)
        self.assertAlmostEqual(result["median_service_dynamic_cpu_change_percent"]["api"], 50.0)
        self.assertAlmostEqual(result["median_service_dynamic_cpu_change_percent"]["db"], 0.0)
        self.assertEqual(result["services_exceeding_threshold"], ["api"])
        self.assertTrue(result["exceeds_threshold"]["dynamic_joules"])

    def test_cpu_only_without_meter_and_medians_across_pairs(self):
        idle = {"api": 0}
        for number, candidate in ((1, 11), (2, 9), (3, 12)):
            self.pair(number, ({"api": 10}, idle), ({"api": candidate}, idle))
        result = report(self.evidence, 5)
        self.assertIsNone(result["median_change_percent"]["joules"])
        self.assertAlmostEqual(result["median_change_percent"]["cpu_seconds"], 10)
        self.assertEqual(
            [entry["pair"] for entry in result["pairs"]], ["pair-1", "pair-2", "pair-3"]
        )

    def test_rejects_failed_workload_restart_and_mismatched_services(self):
        cases = {
            "failed": lambda leg: (leg / "workload.json").write_text(
                '{"seconds": 100, "exit_code": 1}'
            ),
            "restart": lambda leg: write_cpu(leg / "cpu-workload-after.tsv", {"api": 0}),
            "services": lambda leg: write_cpu(leg / "cpu-workload-before.tsv", {"web": 1}),
        }
        for name, damage in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as directory:
                self.evidence = Path(directory)
                self.pair(1, ({"api": 10}, {"api": 0}), ({"api": 10}, {"api": 0}))
                damage(self.evidence / "pair-1" / "candidate")
                with self.assertRaises(ValueError):
                    report(self.evidence, 5)

    def test_accepts_cold_meter_startup_before_the_counter_window(self):
        self.pair(
            1,
            ({"api": 10}, {"api": 0}),
            ({"api": 10}, {"api": 0}),
            baseline={"joules": 1000, "idle_watts": 8},
            candidate={"joules": 1000, "idle_watts": 8},
        )
        # Seen on one runner: the stopwatch ran 16.9 s longer than the 109.9 s counter window.
        (self.evidence / "pair-1" / "baseline" / "workload.json").write_text(
            '{"seconds": 116.9, "exit_code": 0}'
        )
        self.assertIsNotNone(report(self.evidence, 5)["pairs"][0]["baseline"]["joules"])

    def test_linux_rapl_meter_handles_counter_wrap(self):
        self.pair(1, ({"api": 10}, {"api": 0}), ({"api": 12}, {"api": 0}))
        for side, joules, start in (
            ("baseline", 1000, 10**6),
            ("candidate", 1100, 262_143_328_850 - 10**6),
        ):
            leg = self.evidence / "pair-1" / side
            write_rapl(leg / "workload-meter.json", joules, 100, start)
            write_rapl(leg / "idle-meter.json", 800, 100)
        result = report(self.evidence, 5)
        self.assertAlmostEqual(result["pairs"][0]["candidate"]["joules"], 1100)
        self.assertAlmostEqual(result["median_change_percent"]["joules"], 10)
        self.assertAlmostEqual(result["median_change_percent"]["dynamic_joules"], 50)
        meter = self.evidence / "pair-1" / "candidate" / "workload-meter.json"
        for damage in ({"after_uj": [1, 2]}, {"elapsed_seconds": 50}, {"max_uj": [0]}):
            with self.subTest(damage=damage):
                raw = json.loads(meter.read_text())
                meter.write_text(json.dumps(raw | damage))
                with self.assertRaises(ValueError):
                    report(self.evidence, 5)
                meter.write_text(json.dumps(raw))

    def test_rapl_dram_scope_is_accepted_and_never_paired_with_package_only(self):
        self.pair(1, ({"api": 10}, {"api": 0}), ({"api": 10}, {"api": 0}))
        for side, scope in (("baseline", "cpu-package+dram"), ("candidate", "cpu-package+dram")):
            leg = self.evidence / "pair-1" / side
            for name, joules in (("workload", 1000), ("idle", 800)):
                write_rapl(leg / f"{name}-meter.json", joules, 100)
                raw = json.loads((leg / f"{name}-meter.json").read_text())
                (leg / f"{name}-meter.json").write_text(json.dumps(raw | {"scope": scope}))
        self.assertAlmostEqual(report(self.evidence, 5)["pairs"][0]["baseline"]["joules"], 1000)
        for name in ("workload", "idle"):
            write_rapl(self.evidence / "pair-1" / "candidate" / f"{name}-meter.json", 1000, 100)
        with self.assertRaises(ValueError):
            report(self.evidence, 5)

    def test_rejects_meter_interval_that_does_not_cover_the_window(self):
        self.pair(
            1,
            ({"api": 10}, {"api": 0}),
            ({"api": 10}, {"api": 0}),
            baseline={"joules": 1000, "idle_watts": 8},
            candidate={"joules": 1000, "idle_watts": 8},
        )
        meter = self.evidence / "pair-1" / "candidate" / "workload-meter.json"
        raw = json.loads(meter.read_text())
        raw["after_ticks"], raw["elapsed_seconds"] = 50 * 10_000_000, 50
        meter.write_text(json.dumps(raw))
        with self.assertRaises(ValueError):
            report(self.evidence, 5)

    def test_withholds_energy_when_idle_power_shows_other_host_activity(self):
        load, idle = {"api": 10}, {"api": 0}
        self.pair(
            1,
            (load, idle),
            ({"api": 12}, idle),
            baseline={"joules": 9700, "idle_watts": 80},
            candidate={"joules": 8600, "idle_watts": 35},
        )
        self.pair(
            2,
            (load, idle),
            ({"api": 12}, idle),
            baseline={"joules": 4100, "idle_watts": 29.4},
            candidate={"joules": 4400, "idle_watts": 29.2},
        )
        result = report(self.evidence, 5)
        contaminated, clean = result["pairs"]
        self.assertIn("80.0 W vs 35.0 W", contaminated["energy_inconclusive"])
        self.assertIsNone(contaminated["change_percent"]["joules"])
        self.assertIsNone(contaminated["change_percent"]["dynamic_joules"])
        self.assertAlmostEqual(contaminated["change_percent"]["cpu_seconds"], 20)
        self.assertIsNone(clean["energy_inconclusive"])
        self.assertEqual(result["energy_inconclusive_pairs"], ["pair-1"])
        self.assertAlmostEqual(result["median_change_percent"]["joules"], 100 * (4400 / 4100 - 1))
        self.assertAlmostEqual(result["median_change_percent"]["cpu_seconds"], 20)

    def test_does_not_flag_near_idle_services(self):
        idle = {"api": 0, "sidecar": 0}
        self.pair(1, ({"api": 10, "sidecar": 0.01}, idle), ({"api": 10, "sidecar": 0.02}, idle))
        result = report(self.evidence, 5)
        self.assertAlmostEqual(result["median_service_cpu_change_percent"]["sidecar"], 100)
        self.assertEqual(result["services_exceeding_threshold"], [])

    def test_reads_perf_counts_per_container_and_rejects_scaled_counts(self):
        def write_perf(side, instructions, enabled="100.00"):
            leg = self.evidence / "pair-1" / side
            (leg / "perf-workload.tsv.services").write_text("cg/api\tapi\ncg/db\tdb\n")
            # Format of perf stat -x '\t' --for-each-cgroup; db never ran in this window.
            (leg / "perf-workload.tsv").write_text(
                "# started on Thu Nov 26 23:22:43 2026\n\n"
                f"{instructions}\t\tinstructions\tcg/api\t128391800\t{enabled}\t\t\n"
                f"{instructions // 3}\t\tcycles\tcg/api\t128391800\t100.00\t\t\n"
                "<not counted>\t\tinstructions\tcg/db\t0\t100.00\t\t\n"
                "<not counted>\t\tcycles\tcg/db\t0\t100.00\t\t\n"
            )

        idle = {"api": 0, "db": 0}
        self.pair(1, ({"api": 10, "db": 1}, idle), ({"api": 11, "db": 1}, idle))
        write_perf("baseline", 1000)
        write_perf("candidate", 1250)
        result = report(self.evidence, 5)
        self.assertEqual(
            result["pairs"][0]["candidate"]["service_instructions"], {"api": 1250, "db": 0}
        )
        self.assertAlmostEqual(result["median_change_percent"]["instructions"], 25)
        self.assertAlmostEqual(result["median_service_instructions_change_percent"]["api"], 25)
        self.assertIsNone(result["median_service_instructions_change_percent"]["db"])
        write_perf("candidate", 1250, enabled="61.30")
        with self.assertRaises(ValueError):
            report(self.evidence, 5)
        (self.evidence / "pair-1" / "candidate" / "perf-workload.tsv").unlink()
        with self.assertRaises(ValueError):
            report(self.evidence, 5)

    def test_linux_rapl_samples_handle_multiple_wraps_and_separate_package_and_dram(self):
        self.pair(1, ({"api": 10}, {"api": 0}), ({"api": 12}, {"api": 0}))
        limit = (
            35_000_000  # 35 J wrap limit so a 100 J window wraps twice without wrapping within 1 s
        )
        for side, pkg_w, dram_w in (("baseline", 10.0, 2.5), ("candidate", 12.0, 3.0)):
            leg = self.evidence / "pair-1" / side
            for name, seconds, pw, dw in (("workload", 10, pkg_w, dram_w), ("idle", 10, 4.0, 1.0)):
                (leg / f"{name}.json").write_text(json.dumps({"seconds": seconds, "exit_code": 0}))
                rows = []
                p_uj, d_uj = 1_000_000, 500_000
                for t in range(seconds + 1):
                    rows.append(f"{t:.3f}\tpackage-0\t{p_uj}")
                    rows.append(f"{t:.3f}\tpackage-0:dram\t{d_uj}")
                    p_uj = (p_uj + round(pw * 1_000_000)) % limit
                    d_uj = (d_uj + round(dw * 1_000_000)) % limit
                (leg / f"{name}-rapl-samples.tsv").write_text("\n".join(rows) + "\n")
                (leg / f"{name}-meter.json").write_text(
                    json.dumps(
                        {
                            "backend": "linux-rapl",
                            "scope": "cpu-package+dram",
                            "device": "host:2",
                            "zones": ["package-0", "package-0:dram"],
                            "before_uj": [1_000_000, 500_000],
                            "after_uj": [
                                (1_000_000 + round(pw * seconds * 1_000_000)) % limit,
                                (500_000 + round(dw * seconds * 1_000_000)) % limit,
                            ],
                            "max_uj": [limit, limit],
                            "elapsed_seconds": seconds,
                        }
                    )
                )
        result = report(self.evidence, 5)
        base = result["pairs"][0]["baseline"]
        self.assertAlmostEqual(base["package_joules"], 100.0)
        self.assertAlmostEqual(base["dram_joules"], 25.0)
        self.assertAlmostEqual(base["joules"], 125.0)
        self.assertAlmostEqual(base["dynamic_package_joules"], 60.0)
        self.assertAlmostEqual(base["dynamic_dram_joules"], 15.0)
        self.assertAlmostEqual(base["dynamic_joules"], 75.0)
        self.assertAlmostEqual(base["power_watts_median"], 12.5)
        self.assertAlmostEqual(base["power_watts_max"], 12.5)
        self.assertAlmostEqual(base["idle_watts_stdev"], 0.0)
        self.assertAlmostEqual(
            result["median_change_percent"]["dynamic_joules"], 100 * (100 / 75 - 1)
        )

    def test_cooldown_uses_cpu_idle_before_and_records_host_telemetry(self):
        self.pair(1, ({"api": 10}, {"api": 1}), ({"api": 10}, {"api": 1}))
        leg = self.evidence / "pair-1" / "baseline"
        # Simulate 5 s of CPU during cooldown before the idle window starts.
        write_cpu(leg / "cpu-idle-before.tsv", {"api": 16_000_000})
        write_cpu(leg / "cpu-idle-after.tsv", {"api": 17_000_000})
        telemetry = {
            "pkg_temp_before_c": 42.5,
            "pkg_temp_after_c": 58.0,
            "pkg_temp_idle_after_c": 45.0,
            "cooldown_seconds": 15,
            "governor": "performance",
            "turbo_disabled": True,
        }
        (leg / "host-telemetry.json").write_text(json.dumps(telemetry))
        result = report(self.evidence, 5)
        base = result["pairs"][0]["baseline"]
        self.assertAlmostEqual(base["service_dynamic_cpu_seconds"]["api"], 9.0)
        self.assertEqual(base["host_telemetry"], telemetry)

    def test_perf_service_cycles_attribution(self):
        def write_perf(side, api_cycles, db_cycles, extra=None):
            leg = self.evidence / "pair-1" / side
            (leg / "perf-workload.tsv.services").write_text("cg/api\tapi\ncg/db\tdb\n")
            lines = [
                f"{api_cycles * 2}\t\tinstructions\tcg/api\t100\t100.00\t\t",
                f"{api_cycles}\t\tcycles\tcg/api\t100\t100.00\t\t",
                f"{db_cycles * 2}\t\tinstructions\tcg/db\t100\t100.00\t\t",
                f"{db_cycles}\t\tcycles\tcg/db\t100\t100.00\t\t",
            ]
            if extra:
                lines.append(extra)
            (leg / "perf-workload.tsv").write_text("\n".join(lines) + "\n")

        self.pair(
            1,
            ({"api": 10, "db": 10}, {"api": 0, "db": 0}),
            ({"api": 12, "db": 10}, {"api": 0, "db": 0}),
            baseline={"joules": 1000, "idle_watts": 8},
            candidate={"joules": 1040, "idle_watts": 8},
        )
        write_perf("baseline", 300, 100)
        write_perf("candidate", 360, 100)
        result = report(self.evidence, 5)
        base = result["pairs"][0]["baseline"]
        self.assertEqual(base["service_cycles"], {"api": 300, "db": 100})
        # Dynamic joules = 200; api has 3/4 of cycles even though CPU was 50/50.
        self.assertAlmostEqual(base["service_dynamic_joules_by_cycles"]["api"], 150.0)
        self.assertAlmostEqual(base["service_dynamic_joules_by_cycles"]["db"], 50.0)
        self.assertAlmostEqual(result["median_service_cycles_change_percent"]["api"], 20.0)
        write_perf("candidate", 360, 100, extra="100\t\tcache-misses\tcg/api\t100\t100.00\t\t")
        with self.assertRaises(ValueError):
            report(self.evidence, 5)

    def test_reads_revisions_from_identity(self):
        rev_a = "a" * 40
        rev_b = "b" * 40
        self.pair(1, ({"api": 10}, {"api": 0}), ({"api": 12}, {"api": 0}))
        (self.evidence / "identity.txt").write_text(
            f"meter=none\nbaseline_revision={rev_a}\ncandidate_revision={rev_b}\n"
        )
        result = report(self.evidence, 5)
        self.assertEqual(result["revisions"], {"baseline": rev_a, "candidate": rev_b})

    def test_markdown_cli(self):
        self.pair(1, ({"api": 10}, {"api": 0}), ({"api": 12}, {"api": 0}))
        run = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).with_name("report.py")),
                str(self.evidence),
                "--markdown",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertIn("CPU and energy benchmark (1 pair)", run.stdout)
        self.assertIn("| Active CPU (above idle) |", run.stdout)
        self.assertIn("| api | +20.0% | +20.0% | Above +5% |", run.stdout)
        self.assertNotIn("| Total metered energy |", run.stdout)
        self.assertNotIn("Energy withheld", run.stdout)

    def test_markdown_flags_total_cpu_and_reports_active_cpu_separately(self):
        self.pair(1, ({"api": 10}, {"api": 2}), ({"api": 12}, {"api": 4}))
        run = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).with_name("report.py")),
                str(self.evidence),
                "--markdown",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertIn("Active CPU changed +0.0%", run.stdout)
        self.assertIn("Total CPU rose more than +5% for `api`.", run.stdout)

    def test_markdown_with_meter_perf_and_inconclusive_idle_power(self):
        def write_perf(leg_name, api_inst, api_cycles):
            leg = self.evidence / "pair-1" / leg_name
            (leg / "perf-workload.tsv.services").write_text("cg/api\tapi\n")
            lines = [
                f"{api_inst}\t\tinstructions\tcg/api\t100\t100.00\t\t",
                f"{api_cycles}\t\tcycles\tcg/api\t100\t100.00\t\t",
            ]
            (leg / "perf-workload.tsv").write_text("\n".join(lines) + "\n")

        self.pair(
            1,
            ({"api": 10}, {"api": 1}),
            ({"api": 13}, {"api": 1}),
            baseline={"joules": 1000, "idle_watts": 8},
            candidate={"joules": 1300, "idle_watts": 12},
        )
        write_perf("baseline", 1000, 500)
        write_perf("candidate", 1400, 700)
        run = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).with_name("report.py")),
                str(self.evidence),
                "--markdown",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertNotIn("| Total metered energy |", run.stdout)
        self.assertNotIn("1300 J", run.stdout)
        self.assertIn("| Instructions Change |", run.stdout)
        self.assertIn("Energy withheld for pair-1", run.stdout)


if __name__ == "__main__":
    unittest.main()
