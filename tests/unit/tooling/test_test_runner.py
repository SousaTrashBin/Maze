"""Serial and process-isolated test runs must preserve unittest outcomes."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests.support.paths import PROJECT_ROOT


class TestRunnerTests(unittest.TestCase):
    def test_crashed_worker_cannot_leave_a_stale_success_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "probes"
            package.mkdir()
            (package / "__init__.py").touch()
            (package / "test_crash.py").write_text(
                "import os, unittest\nclass Probe(unittest.TestCase):\n"
                " def test_crash(self): os._exit(7)\n"
            )
            report = root / "results.json"
            report.write_text('{"successful": true}')
            result = self.run_suite(package, root, 2, report)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(report.exists())

    @unittest.skipUnless(os.name == "posix", "process-group cleanup is used on Linux/macOS")
    def test_cancellation_reaps_worker_descendants(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "probes"
            package.mkdir()
            (package / "__init__.py").touch()
            (package / "test_sleep.py").write_text(
                "import subprocess,sys,time,unittest\nfrom pathlib import Path\n"
                "class Probe(unittest.TestCase):\n def test_sleep(self):\n"
                "  child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'])\n"
                f"  Path({str(root / 'child.pid')!r}).write_text(str(child.pid))\n"
                "  try: time.sleep(60)\n  finally: child.terminate(); child.wait()\n"
            )
            command = [
                sys.executable,
                "-m",
                "scripts.run_tests",
                str(package),
                "--top-level",
                str(root),
                "--workers",
                "2",
            ]
            with subprocess.Popen(
                command, cwd=PROJECT_ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            ) as runner:
                try:
                    deadline = time.monotonic() + 10
                    while not (root / "child.pid").exists() and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertTrue((root / "child.pid").exists())
                    child_pid = int((root / "child.pid").read_text())
                    runner.send_signal(signal.SIGTERM)
                    self.assertNotEqual(runner.wait(timeout=10), 0)
                    # A killed orphan can briefly remain as a zombie pending init's reap.
                    states = subprocess.run(
                        ["ps", "-o", "stat=", "-p", str(child_pid)], capture_output=True, text=True
                    ).stdout.strip()
                    self.assertTrue(not states or states.startswith("Z"), states)
                finally:
                    if runner.poll() is None:
                        runner.terminate()
                        runner.wait(timeout=10)

    def test_serial_parallel_inventory_fixtures_and_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "probes"
            package.mkdir()
            (package / "__init__.py").touch()
            (package / "test_first.py").write_text(
                "import unittest\n"
                "class Probe(unittest.TestCase):\n"
                " @classmethod\n"
                " def setUpClass(cls): cls.ready = True\n"
                " def test_ready(self): self.assertTrue(self.ready)\n"
                " @unittest.skip('explicit skip')\n"
                " def test_skip(self): pass\n"
                " @unittest.expectedFailure\n"
                " def test_expected(self): self.fail('expected')\n"
            )
            (package / "test_second.py").write_text(
                "import unittest\n"
                "class Probe(unittest.TestCase):\n"
                " def test_ready(self): self.assertEqual(2 + 2, 4)\n"
            )
            reports = []
            for workers in (1, 2):
                report = root / f"{workers}.json"
                result = self.run_suite(package, root, workers, report)
                self.assertEqual(result.returncode, 0, result.stdout)
                reports.append(json.loads(report.read_text()))
            self.assertEqual(reports[0]["inventory"], reports[1]["inventory"])
            for report in reports:
                self.assertEqual(report["tests_run"], 4)
                self.assertEqual(report["skipped"], 1)
                self.assertEqual(report["expected_failures"], 1)
                self.assertTrue(report["successful"])
            (package / "test_second.py").write_text(
                "import unittest\n"
                "class Probe(unittest.TestCase):\n"
                " def test_failure(self): self.fail('visible failure')\n"
            )
            failed = self.run_suite(package, root, 2, root / "failure.json")
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("visible failure", failed.stdout)

    @staticmethod
    def run_suite(package, root, workers, report):
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "scripts.run_tests",
                str(package),
                "--top-level",
                str(root),
                "--workers",
                str(workers),
                "--timings",
                str(report),
            ],
            cwd=PROJECT_ROOT,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=30,
        )
