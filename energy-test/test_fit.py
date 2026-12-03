import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from fit import fit, observations
from test_report import write_leg

TRUE = {"cycles": 2e-10, "net_bytes": 5e-9, "io_ops": 3e-5, "io_bytes": 1e-9}


def row(name, cycles, net=0, ops=0, size=0):
    values = {"cycles": cycles, "net_bytes": net, "io_ops": ops, "io_bytes": ops * size}
    return {"leg": name, "joules": sum(TRUE[t] * v for t, v in values.items()), **values}


# Calibration-shaped legs: each kind moves one term, at two levels.
CALIBRATION = [
    row(f"{kind}-{scale}", *args)
    for scale in (1, 2)
    for kind, args in {
        "cpu": (1e11 * scale,),
        "net": (2e10 * scale, 2e10 * scale),
        "disk4k": (5e9 * scale, 0, 1e5 * scale, 4096),
        "disk64k": (6e9 * scale, 0, 1e5 * scale, 65536),
    }.items()
]


class FitTests(unittest.TestCase):
    def test_recovers_known_coefficients_from_calibration_legs(self):
        result = fit(CALIBRATION)
        for term, value in TRUE.items():
            self.assertAlmostEqual(result["coefficients"][term] / value, 1, places=6)
        self.assertAlmostEqual(result["r_squared"], 1)
        self.assertEqual(result["negative_terms"], [])
        self.assertAlmostEqual(result["readable"]["net_bytes"]["value"], 5)

    def test_recovers_known_instructions_coefficient(self):
        rows = [dict(leg, instructions=2 * leg["cycles"]) for leg in CALIBRATION]
        result = fit(rows, ("instructions", "net_bytes", "io_ops", "io_bytes"))
        expected = TRUE["cycles"] / 2
        self.assertAlmostEqual(result["coefficients"]["instructions"] / expected, 1, places=6)
        readable = result["readable"]["instructions"]
        self.assertEqual(readable["unit"], "nJ per instruction")
        self.assertAlmostEqual(readable["value"], expected * 1e9)

    def test_cli_rejects_invalid_options(self):
        for option, value, error in (
            ("--terms", "cycles,unknown", "terms must come from"),
            ("--disk-device-joules-per-gb", "-1", "disk coefficient must be non-negative"),
        ):
            with self.subTest(option=option):
                command = [
                    sys.executable,
                    str(Path(__file__).with_name("fit.py")),
                    "evidence",
                    option,
                    value,
                ]
                run = subprocess.run(command, capture_output=True, text=True)
                self.assertEqual(run.returncode, 2, run.stderr)
                self.assertIn(error, run.stderr)

    def test_cli_accepts_instructions_term(self):
        with tempfile.TemporaryDirectory() as directory:
            command = [
                sys.executable,
                str(Path(__file__).with_name("fit.py")),
                directory,
                "--terms",
                "instructions",
            ]
            run = subprocess.run(command, capture_output=True, text=True)
        self.assertNotEqual(run.returncode, 2, run.stderr)

    def test_disk_device_estimate_stays_separate(self):
        result = fit(CALIBRATION, disk_joules_per_gb=2)
        disk = next(r for r in result["residuals"] if r["leg"] == "disk64k-1")
        self.assertAlmostEqual(disk["estimated_disk_device_joules"], 2 * 1e5 * 65536 / 1e9)
        self.assertAlmostEqual(disk["predicted_joules"], disk["measured_joules"])
        self.assertNotIn("estimated_disk_device_joules", fit(CALIBRATION)["residuals"][0])

    def test_rejects_term_without_variation(self):
        cpu_only = [row(f"cpu-{n}", 1e10 * n) for n in range(1, 8)]
        with self.assertRaisesRegex(ValueError, "net_bytes has no independent variation"):
            fit(cpu_only)
        self.assertAlmostEqual(fit(cpu_only, ("cycles",))["coefficients"]["cycles"], 2e-10)

    def test_reads_legs_from_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            leg = Path(directory) / "pair-1" / "baseline"
            write_leg(leg, {"api": 10}, {"api": 0}, joules=1000, idle_watts=8)
            (leg / "perf-workload.tsv.services").write_text("cg/api\tapi\n")
            (leg / "perf-workload.tsv").write_text(
                "7\t\tinstructions\tcg/api\t1\t100.00\n3\t\tcycles\tcg/api\t1\t100.00\n"
            )
            (leg / "resource-samples.summary.json").write_text(
                json.dumps(
                    {
                        "services": {
                            "api": {
                                "network_tx_bytes": 11,
                                "network_rx_bytes": 99,
                                "read_operations": 1,
                                "write_operations": 2,
                                "read_bytes": 4096,
                                "write_bytes": 8192,
                            }
                        }
                    }
                )
            )
            [found] = observations([Path(directory)])
        self.assertEqual(
            (
                found["instructions"],
                found["cycles"],
                found["net_bytes"],
                found["io_ops"],
                found["io_bytes"],
            ),
            (7, 3, 11, 3, 12288),
        )
        self.assertAlmostEqual(found["joules"], 200)


if __name__ == "__main__":
    unittest.main()
