"""Runtime provenance follows the selected files and the actual listening process."""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.source import source_identity
from orchestrator.evaluation.runtime.pilot import PilotCase, run_case
from orchestrator.evaluation.runtime.provenance import (
    InputSnapshot,
    VerificationStatus,
    checkout_provenance,
    listener_provenance,
)


class RuntimeProvenanceTests(unittest.TestCase):
    def git(self, source: Path, *arguments: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(source), *arguments], text=True, stderr=subprocess.PIPE
        ).strip()

    def test_untracked_and_ignored_snapshots_do_not_inherit_parent_checkout_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "tracked.txt").write_text("Repository content")
            (root / ".gitignore").write_text("ignored-snapshot/\n")
            self.git(root, "init", "--quiet")
            self.git(root, "add", ".")
            self.git(
                root,
                "-c",
                "user.name=MAZE Test",
                "-c",
                "user.email=maze@example.invalid",
                "commit",
                "--quiet",
                "-m",
                "fixture",
            )
            for name in ("untracked-snapshot", "ignored-snapshot"):
                with self.subTest(name=name):
                    source = root / name
                    source.mkdir()
                    (source / "Source.java").write_text("Materialized fixture source")
                    observed = checkout_provenance(source, "materialized-source-fingerprint")
                    self.assertIs(observed.status, VerificationStatus.UNAVAILABLE)
                    self.assertIsNone(observed.revision)
                    self.assertIsNone(observed.dirty)
                    self.assertTrue(observed.reason)

    def test_checkout_checks_selected_source_and_preserves_unavailable_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "provider"
            source.mkdir()
            (source / "source.java").write_text("original")
            self.git(root, "init", "--quiet")
            self.git(root, "add", ".")
            self.git(
                root,
                "-c",
                "user.name=MAZE Test",
                "-c",
                "user.email=maze@example.invalid",
                "commit",
                "--quiet",
                "-m",
                "fixture",
            )
            revision = self.git(root, "rev-parse", "HEAD")
            clean = checkout_provenance(source, revision)
            self.assertIs(clean.status, VerificationStatus.VERIFIED)
            self.assertEqual(clean.revision, revision)
            self.assertFalse(clean.dirty)
            self.assertEqual(clean.source_prefix, "provider")
            self.assertIs(checkout_provenance(source, "0" * 40).status, VerificationStatus.MISMATCH)
            (root / "unrelated.txt").write_text("outside the selected source")
            self.assertIs(checkout_provenance(source, revision).status, VerificationStatus.VERIFIED)
            for staged in (False, True):
                with self.subTest(staged=staged):
                    (source / "source.java").write_text("modified")
                    if staged:
                        self.git(root, "add", "provider/source.java")
                    changed = checkout_provenance(source, revision)
                    self.assertIs(changed.status, VerificationStatus.MISMATCH)
                    self.assertTrue(changed.dirty)
            self.git(root, "restore", "--staged", "provider/source.java")
            self.git(root, "restore", "provider/source.java")
            (source / "untracked.java").write_text("new source")
            self.assertIs(checkout_provenance(source, revision).status, VerificationStatus.MISMATCH)
        with tempfile.TemporaryDirectory() as directory:
            unavailable = checkout_provenance(Path(directory), "source-fingerprint")
            self.assertIs(unavailable.status, VerificationStatus.UNAVAILABLE)
            self.assertIsNone(unavailable.revision)
            self.assertIsNone(unavailable.dirty)
            self.assertTrue(unavailable.reason)

    def test_build_outputs_do_not_hide_modified_build_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            (source / "pom.xml").write_text("original build")
            (source / "Source.java").write_text("original source")
            snapshot = InputSnapshot.capture(source)
            build = root / "build"
            shutil.copytree(source, build)
            (build / "target").mkdir()
            (build / "target/output.jar").write_bytes(b"compiled output")
            snapshot.verify(build, allow_outputs=True)
            (build / "Extra.java").write_text("unrecorded source")
            with self.assertRaisesRegex(ValueError, "input"):
                snapshot.verify(build, allow_outputs=True)
            (build / "Extra.java").unlink()
            for filename in ("pom.xml", "Source.java"):
                with self.subTest(filename=filename):
                    path = build / filename
                    original = path.read_text()
                    path.write_text("mutated input")
                    with self.assertRaisesRegex(ValueError, "input"):
                        snapshot.verify(build, allow_outputs=True)
                    path.write_text(original)
            (build / "Source.java").unlink()
            with self.assertRaisesRegex(ValueError, "input"):
                snapshot.verify(build, allow_outputs=True)
            (source / "New.java").write_text("new input after materialization")
            with self.assertRaisesRegex(ValueError, "input"):
                snapshot.verify(source)

    def test_listener_belongs_to_launched_process_group(self):
        code = (
            "import socket,time; s=socket.socket(); "
            "s.bind(('127.0.0.1',0)); s.listen(); "
            "print(s.getsockname()[1],flush=True); time.sleep(30)"
        )
        with subprocess.Popen(
            [sys.executable, "-c", code],
            stdout=subprocess.PIPE,
            text=True,
            start_new_session=True,
        ) as process:
            try:
                self.assertIsNotNone(process.stdout)
                assert process.stdout is not None
                port = int(process.stdout.readline())
                owned = listener_provenance("127.0.0.1", port, process.pid)
                self.assertIs(owned.status, VerificationStatus.VERIFIED, owned.reason)
                self.assertIn(process.pid, owned.pids)
                unrelated = listener_provenance("127.0.0.1", port, os.getpgrp())
                self.assertIs(unrelated.status, VerificationStatus.MISMATCH, unrelated.reason)
            finally:
                process.terminate()
                process.wait(timeout=5)

    def test_linux_listener_requires_visible_socket_ownership(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            (proc / "net").mkdir()
            (proc / "net/tcp").write_text(
                "header\n0: 0100007F:46A1 00000000:0000 0A 0:0 00:0 0 1000 0 1234\n"
            )
            descriptors = proc / str(os.getpid()) / "fd"
            descriptors.mkdir(parents=True)
            (descriptors / "3").symlink_to("socket:[1234]")

            def selected_path(value):
                return proc / Path(value).relative_to("/proc")

            with (
                patch("orchestrator.evaluation.runtime.provenance.sys.platform", "linux"),
                patch("orchestrator.evaluation.runtime.provenance.Path", new=selected_path),
            ):
                owned = listener_provenance("127.0.0.1", 18081, os.getpgrp())
                self.assertIs(owned.status, VerificationStatus.VERIFIED, owned.reason)
                (descriptors / "3").unlink()
                hidden = listener_provenance("127.0.0.1", 18081, os.getpgrp())
                self.assertIs(hidden.status, VerificationStatus.UNAVAILABLE)

    def test_failed_build_retains_logs_and_cannot_change_its_source_inputs(self):
        async def static_observation(case, source, destination):
            return {"source_fingerprint": source_identity(source)}

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "fixture"
            source.mkdir()
            (source / "Source.java").write_text("original")
            case = PilotCase(
                "mutation",
                "spring",
                source,
                None,
                "http://127.0.0.1:18081",
                "oracle.json",
                "deployment.json",
                "generation.json",
                None,
                {},
                {},
                (
                    sys.executable,
                    "-c",
                    "from pathlib import Path; import sys; "
                    "Path('Source.java').write_text('changed'); "
                    "print('failed build output'); sys.exit(1)",
                ),
                ("unused-provider",),
                ("unused-consumer",),
            )
            destination = root / "evidence"
            with (
                patch(
                    "orchestrator.evaluation.runtime.pilot.static_observation",
                    new=static_observation,
                ),
                patch(
                    "orchestrator.evaluation.runtime.pilot.tool_command",
                    return_value=(sys.executable,),
                ),
                self.assertRaisesRegex(ValueError, "input"),
            ):
                run_case(case, destination, (42,))
            self.assertEqual((source / "Source.java").read_text(), "original")
            self.assertIn("failed build output", (destination / "build.log").read_text())

    def run_pilot_integrity_control(
        self, root: Path, *, stop_listener: bool = False, change_checkout: bool = False
    ) -> Path:
        root = root.resolve()
        source = root / "fixture"
        source.mkdir()
        (source / "Source.java").write_text("original")
        if change_checkout:
            self.git(source, "init", "--quiet")
            self.git(source, "add", ".")
            self.git(
                source,
                "-c",
                "user.name=MAZE Test",
                "-c",
                "user.email=maze@example.invalid",
                "commit",
                "--quiet",
                "-m",
                "fixture",
            )
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        case = PilotCase(
            "integrity",
            "spring",
            source,
            None,
            f"http://127.0.0.1:{port}",
            "oracle.json",
            "deployment.json",
            "generation.json",
            None,
            {},
            {"status": 200, "decoded": True, "value": "okay", "consumer_exit": 0},
            (
                sys.executable,
                "-c",
                "from pathlib import Path; p=Path('provider/target'); "
                "p.mkdir(parents=True); (p/'app.jar').write_text('compiled')",
            ),
            (
                sys.executable,
                "-c",
                "import socket,time; s=socket.socket(); "
                f"s.bind(('127.0.0.1',{port})); s.listen(); time.sleep(30)",
            ),
            (sys.executable, "-c", 'print(\'{"status":200,"decoded":true,"value":"okay"}\')'),
        )
        destination = root / "evidence"
        providers = []
        real_popen, real_run = subprocess.Popen, subprocess.run

        def popen(*args, **kwargs):
            process = real_popen(*args, **kwargs)
            if kwargs.get("start_new_session"):
                providers.append(process)
            return process

        async def static_observation(case, source, destination):
            return {"source_fingerprint": source_identity(source)}

        def runner(command, **kwargs):
            if command[1:3] != ["-m", "orchestrator.evaluation.runtime"]:
                return real_run(command, **kwargs)
            output = Path(command[command.index("--output") + 1])
            output.mkdir()
            seed = int(command[command.index("--seed") + 1])
            (output / "runtime.json").write_text(
                json.dumps(
                    dict(
                        schema_version=2,
                        execution_requested=True,
                        repetitions=1,
                        seed=seed,
                        source_fingerprint=source_identity(destination / "source"),
                        base_url=case.url,
                        runs=[dict(run=1, status="passed", exit_code=0)],
                        admissibility=dict(status="unavailable", reason="Controlled helper."),
                        checkout=dict(
                            status="unavailable",
                            reason="Non-Git snapshot.",
                            revision=None,
                            dirty=None,
                            source_prefix=None,
                        ),
                        checkout_after=dict(
                            status="unavailable",
                            reason="Non-Git snapshot.",
                            revision=None,
                            dirty=None,
                            source_prefix=None,
                        ),
                        deployment=dict(status="unavailable", reason="Controlled helper."),
                    )
                )
            )
            if stop_listener:
                providers[-1].terminate()
                providers[-1].wait(timeout=5)
            elif change_checkout:
                real_run(
                    [
                        "git",
                        "-C",
                        str(source),
                        "-c",
                        "user.name=MAZE Test",
                        "-c",
                        "user.email=maze@example.invalid",
                        "commit",
                        "--quiet",
                        "--allow-empty",
                        "-m",
                        "checkout changed",
                    ],
                    check=True,
                    capture_output=True,
                )
            elif seed == 43:
                (destination / "build/provider/target/app.jar").write_text("changed")
                raise OSError("experiment could not complete")
            return subprocess.CompletedProcess(command, 0, b"", b"")

        with (
            patch(
                "orchestrator.evaluation.runtime.pilot.static_observation", new=static_observation
            ),
            patch(
                "orchestrator.evaluation.runtime.pilot.tool_command", return_value=(sys.executable,)
            ),
            patch(
                "orchestrator.evaluation.runtime.pilot.subprocess.check_output",
                return_value="fixture-tool",
            ),
            patch("orchestrator.evaluation.runtime.pilot.subprocess.Popen", new=popen),
            patch("orchestrator.evaluation.runtime.pilot.subprocess.run", new=runner),
            patch("orchestrator.evaluation.runtime.pilot._http", return_value={"status": 200}),
            self.assertRaisesRegex(
                ValueError,
                "Provider exited|ownership"
                if stop_listener
                else "checkout changed"
                if change_checkout
                else "artifacts changed",
            ),
        ):
            run_case(case, destination, (42, 43))
        self.assertTrue(all(process.poll() is not None for process in providers))
        return destination

    def test_pilot_invalidates_prior_rows_when_artifacts_change_on_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = self.run_pilot_integrity_control(Path(directory))
            for seed in (42, 43):
                row = json.loads((destination / str(seed) / "result.json").read_text())
                self.assertEqual(row["status"], "incomplete")
                self.assertFalse(row["expected_match"])
                self.assertTrue(row["observed_expected_match"])
                self.assertEqual(row["admissibility"]["status"], "mismatch")

    def test_pilot_checks_listener_again_after_generated_experiment(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = self.run_pilot_integrity_control(Path(directory), stop_listener=True)
            row = json.loads((destination / "42/result.json").read_text())
            self.assertEqual(row["experiment_status"], "incomplete")

    def test_pilot_rechecks_checkout_even_when_source_bytes_are_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = self.run_pilot_integrity_control(Path(directory), change_checkout=True)
            row = json.loads((destination / "42/result.json").read_text())
            self.assertEqual(row["status"], "incomplete")
            self.assertIn("checkout changed", row["admissibility"]["reason"])


if __name__ == "__main__":
    unittest.main()
