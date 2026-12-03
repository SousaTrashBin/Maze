import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from campaign import campaign, pairs


def pair(cpu, dynamic, joules, services, withheld=False):
    return {
        "pair": "pair-1",
        "change_percent": {
            "cpu_seconds": cpu,
            "dynamic_joules": None if withheld else dynamic,
            "joules": None if withheld else joules,
        },
        "energy_inconclusive": "idle differs" if withheld else None,
        "service_cpu_change_percent": services,
    }


class CampaignTests(unittest.TestCase):
    def test_qualifies_when_controls_rise_above_quiet_unchanged_pairs(self):
        unchanged = [pair(1, -2, 0.5, {"seat": 7, "gateway": 2}) for _ in range(10)]
        control = [pair(35, 40, 6, {"seat": 50, "gateway": 3}) for _ in range(10)]
        result = campaign(unchanged, control)
        self.assertTrue(result["qualified"])
        self.assertTrue(result["metrics"]["joules"]["qualified"])
        self.assertFalse(result["metrics"]["joules"]["judged"])
        # Seat's noise band (7%) is above the 5% threshold but its control rise clears it.
        self.assertEqual(result["flagged_services"], ["seat"])

    def test_significance_needs_a_consistent_rise_across_pairs(self):
        quiet = [-3, -2, -1, 0, 1, 2, 3, -2, 1, 0]
        unchanged = [pair(q, q, q, {"seat": q, "price": q}) for q in quiet]
        control = [
            pair(30 + q, 30, 6, {"seat": 20 + q, "price": 400 if i == 0 else q})
            for i, q in enumerate(quiet)
        ]
        result = campaign(unchanged, control)
        seat, price = result["services"]["seat"], result["services"]["price"]
        self.assertLess(seat["p_adjusted"], 0.001)
        self.assertGreater(price["p_adjusted"], 0.05)
        self.assertEqual(result["significant_services"], ["seat"])
        low, high = seat["control_median_interval"]
        self.assertTrue(17 <= low <= seat["control_median"] <= high <= 23)
        self.assertLess(result["metrics"]["cpu_seconds"]["p_control_greater"], 0.001)
        self.assertNotIn("instructions", seat)

    def test_noisy_or_missing_values_fail_closed(self):
        unchanged = [pair(1, 16 if i < 2 else 1, 0, {"a": 1}) for i in range(10)]
        control = [pair(35, 40, 6, {"a": 30}, withheld=i < 2) for i in range(10)]
        result = campaign(unchanged, control)
        self.assertTrue(result["metrics"]["cpu_seconds"]["qualified"])
        self.assertFalse(result["metrics"]["dynamic_joules"]["qualified"])
        self.assertFalse(result["qualified"])
        self.assertEqual(len(result["energy_withheld"]), 2)

    def test_too_few_pairs_is_not_qualified_and_cli_exits_nonzero(self):
        result = campaign([pair(1, 1, 1, {})], [pair(40, 40, 6, {})])
        self.assertFalse(result["qualified"])
        self.assertIn("at least 10", result["insufficient"])
        with tempfile.TemporaryDirectory() as directory:
            runs = []
            for name, entry in (("u", pair(1, 1, 1, {})), ("c", pair(40, 40, 6, {}))):
                run = Path(directory) / name
                run.mkdir()
                (run / "report.json").write_text(json.dumps({"pairs": [entry]}))
                runs.append(str(run))
            command = [
                sys.executable,
                str(Path(__file__).with_name("campaign.py")),
                "--unchanged",
                runs[0],
                "--control",
                runs[1],
            ]
            completed = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(completed.returncode, 1)
            self.assertFalse(json.loads(completed.stdout)["qualified"])

    def test_scores_shorter_cpu_windows_from_samples(self):
        def leg(path, totals):
            """totals: cumulative CPU seconds at 0, 10, 20 and 30 s, split over two services."""
            path.mkdir(parents=True)
            rows = [
                f"{10 * k}\t{service}\t{total * 500_000}"
                for k, total in enumerate(totals)
                for service in "ab"
            ]
            (path / "cpu-samples.tsv").write_text("\n".join(rows) + "\n")

        with tempfile.TemporaryDirectory() as directory:
            runs = {}
            for kind in "uc":
                run = Path(directory) / kind
                entries = []
                for i in range(10):
                    name = f"pair-{i + 1}"
                    leg(run / name / "baseline", [0, 10, 20, 30])
                    if kind == "c":
                        candidate = [0, 12, 24, 36]
                    else:
                        # Unchanged pair 1 is 20% off in the first 10 s only.
                        candidate = [0, 12, 20, 30] if i == 0 else [0, 10, 20, 30]
                    leg(run / name / "candidate", candidate)
                    entries.append({**pair(1 if kind == "u" else 35, 1, 1, {}), "pair": name})
                (run / "report.json").write_text(json.dumps({"pairs": entries}))
                runs[kind] = str(run)
            result = campaign(pairs([runs["u"]]), pairs([runs["c"]]))
            self.assertEqual(list(result["cpu_windows"]), ["10", "20", "30"])
            self.assertEqual(result["cpu_windows"]["10"]["unchanged_within"], "9/10")
            self.assertEqual(result["cpu_windows"]["20"]["unchanged_within"], "10/10")
            self.assertEqual(result["cpu_windows"]["30"]["control_above"], "10/10")
            self.assertTrue(all(window["qualified"] for window in result["cpu_windows"].values()))
            self.assertEqual(
                campaign([pair(1, 1, 1, {})] * 10, [pair(35, 1, 1, {})] * 10)["cpu_windows"], {}
            )
            self.assertEqual(
                campaign([pair(1, 1, 1, {})] * 10, [pair(35, 1, 1, {})] * 10)["energy_windows"], {}
            )

    def test_scores_shorter_energy_windows_from_rapl_samples(self):
        limit = 50_000_000  # 50 J wrap limit

        def write_rapl_leg(path, watts):
            path.mkdir(parents=True)
            rows = []
            uj = 1_000_000
            for t in range(31):
                rows.append(f"{t:.3f}\tpackage-0\t{uj}")
                uj = (uj + round(watts * 1_000_000)) % limit
            (path / "workload-rapl-samples.tsv").write_text("\n".join(rows) + "\n")
            (path / "workload-meter.json").write_text(
                json.dumps(
                    {
                        "backend": "linux-rapl",
                        "scope": "cpu-package",
                        "device": "host:1",
                        "zones": ["package-0"],
                        "before_uj": [1_000_000],
                        "after_uj": [uj],
                        "max_uj": [limit],
                        "elapsed_seconds": 30,
                    }
                )
            )

        with tempfile.TemporaryDirectory() as directory:
            runs = {}
            for kind in "uc":
                run = Path(directory) / kind
                entries = []
                for i in range(10):
                    name = f"pair-{i + 1}"
                    write_rapl_leg(run / name / "baseline", 15.0)
                    write_rapl_leg(run / name / "candidate", 15.0 if kind == "u" else 20.0)
                    entries.append(
                        {
                            **pair(
                                1 if kind == "u" else 35,
                                0 if kind == "u" else 50,
                                0 if kind == "u" else 33,
                                {},
                            ),
                            "pair": name,
                            "baseline": {"idle_watts": 5.0},
                            "candidate": {"idle_watts": 5.0},
                        }
                    )
                (run / "report.json").write_text(json.dumps({"pairs": entries}))
                runs[kind] = str(run)
            result = campaign(pairs([runs["u"]]), pairs([runs["c"]]))
            self.assertEqual(list(result["energy_windows"]), ["10", "20", "30"])
            self.assertEqual(result["energy_windows"]["10"]["unchanged_within"], "10/10")
            self.assertEqual(result["energy_windows"]["10"]["control_above"], "10/10")
            self.assertTrue(all(w["qualified"] for w in result["energy_windows"].values()))

    def test_per_service_cycle_significance(self):
        quiet = [-2, -1, 0, 1, 2, -1, 0, 1, -2, 2]
        unchanged = [
            {
                **pair(q, q, q, {"seat": q, "db": q}),
                "service_cycles_change_percent": {"seat": q, "db": q},
            }
            for q in quiet
        ]
        control = [
            {
                **pair(30 + q, 30, 6, {"seat": 25 + q, "db": q}),
                "service_cycles_change_percent": {"seat": 25 + q, "db": q},
            }
            for q in quiet
        ]
        result = campaign(unchanged, control)
        self.assertEqual(result["significant_cycle_services"], ["seat"])
        self.assertLess(result["services"]["seat"]["cycles"]["p_adjusted"], 0.001)
