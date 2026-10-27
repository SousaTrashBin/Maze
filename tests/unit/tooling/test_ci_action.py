"""Consumer Git inputs are literal and baseline checkout cannot run repository hooks."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from scripts.ci_action import Invocation, checkout_baseline, prepare, publish
from tests.support.paths import PROJECT_ROOT


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


class CiCheckoutTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "application with spaces"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "test@example.invalid")
        git(self.repo, "config", "user.name", "Test")
        (self.repo / "service").mkdir()
        (self.repo / "service/source.java").write_text("baseline")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "baseline")
        self.base = git(self.repo, "rev-parse", "HEAD")
        (self.repo / "service/source.java").write_text("candidate")
        git(self.repo, "commit", "-qam", "candidate")
        self.revision = git(self.repo, "rev-parse", "HEAD")
        self.run = self.root / "invocation"
        (self.run / "reports").mkdir(parents=True)
        environment = patch.dict(
            os.environ,
            {
                "GITHUB_WORKSPACE": str(self.repo),
                "GITHUB_REPOSITORY": "example/app",
                "GITHUB_OUTPUT": str(self.root / "outputs"),
                "GITHUB_STEP_SUMMARY": str(self.root / "summary"),
            },
        )
        environment.start()
        self.addCleanup(environment.stop)

    def test_actual_checkout_revision_and_literal_manifest_path(self):
        manifest = "config $(touch SHOULD_NOT_EXIST).json"
        (self.repo / "service" / manifest).write_text("{}")
        with patch.dict(
            os.environ,
            {
                "GITHUB_WORKSPACE": str(self.repo),
                "GITHUB_SHA": "wrong-event-sha",
                "MAZE_TARGET": "service",
                "MAZE_DEPLOYMENT_CONTEXT": manifest,
            },
        ):
            prepare(self.run)
        invocation = Invocation.load(self.run)
        self.assertEqual(invocation.source_revision, self.revision)
        self.assertEqual(invocation.baseline_revision, "")
        self.assertIn(str((self.repo / "service" / manifest).resolve()), invocation.arguments)
        self.assertFalse((self.repo / "SHOULD_NOT_EXIST").exists())
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.revision)

    def test_dirty_source_invalid_boolean_and_manifest_escape_are_rejected(self):
        with patch.dict(os.environ, {"GITHUB_WORKSPACE": str(self.repo), "MAZE_TARGET": "service"}):
            with patch.dict(os.environ, {"MAZE_CACHE": "yes"}):
                with self.assertRaisesRegex(ValueError, "true or false"):
                    prepare(self.run)
            with patch.dict(os.environ, {"MAZE_CHAIN_LENGTH": "1"}):
                with self.assertRaisesRegex(ValueError, "at least 2"):
                    prepare(self.run)
            with patch.dict(os.environ, {"MAZE_DEPLOYMENT_CONTEXT": "../outside.json"}):
                with self.assertRaisesRegex(ValueError, "inside the target"):
                    prepare(self.run)
            (self.repo / "service/source.java").write_text("dirty")
            with self.assertRaisesRegex(ValueError, "tracked modifications"):
                prepare(self.run)

    def test_baseline_fetches_from_shallow_clone_and_disables_hooks(self):
        clone = self.root / "shallow"
        subprocess.run(
            ["git", "clone", "-q", "--depth=1", self.repo.as_uri(), str(clone)], check=True
        )
        marker = self.root / "hook-ran"
        hook = clone / ".git/hooks/post-checkout"
        hook.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
        hook.chmod(0o755)
        template = self.root / "git-template/hooks"
        template.mkdir(parents=True)
        (template / "post-checkout").write_bytes(hook.read_bytes())
        (template / "post-checkout").chmod(0o755)
        baseline = self.run / "baseline"
        original_shallow = (clone / ".git/shallow").read_bytes()
        with patch.dict(os.environ, {"GIT_TEMPLATE_DIR": str(template.parent)}):
            checkout_baseline(self.base, baseline, self.repo.as_uri(), "")
        self.assertTrue((self.run / "baseline.git/hooks/post-checkout").is_file())
        self.assertEqual((baseline / "service/source.java").read_text(), "baseline")
        self.assertEqual(git(clone, "rev-parse", "HEAD"), self.revision)
        self.assertFalse(marker.exists())
        self.assertEqual((clone / ".git/shallow").read_bytes(), original_shallow)
        with self.assertRaisesRegex(ValueError, "Git fetch failed"):
            checkout_baseline("0" * 40, self.run / "absent", self.repo.as_uri(), "")

    def test_pr_base_selection_missing_target_and_cleanup(self):
        event = self.root / "event.json"
        event.write_text(json.dumps({"pull_request": {"base": {"sha": self.base}}}))
        with patch.dict(
            os.environ, {"MAZE_BASELINE_REF": "pr-base", "GITHUB_EVENT_PATH": str(event)}
        ):
            event.write_text("{}")
            with self.assertRaisesRegex(ValueError, "pull-request event"):
                prepare(self.run)
            event.write_text(json.dumps({"pull_request": {"base": {"sha": self.base}}}))
            (self.repo / "new-service").mkdir()
            (self.repo / "new-service/pom.xml").write_text("<project/>")
            git(self.repo, "add", ".")
            git(self.repo, "commit", "-qm", "add service")

            def fetch_local(revision, destination, url, token):
                self.assertEqual(url, "https://github.com/example/app.git")
                checkout_baseline(revision, destination, self.repo.as_uri(), "")

            with (
                patch.dict(os.environ, {"MAZE_TARGET": "new-service"}),
                patch("scripts.ci_action.checkout_baseline", side_effect=fetch_local),
            ):
                with self.assertRaisesRegex(ValueError, "does not contain the target"):
                    prepare(self.run)
            self.assertEqual(Invocation.load(self.run).baseline_revision, self.base)
            publish(self.run)
            self.assertFalse((self.run / "baseline").exists())

    def test_setup_failure_publishes_false_outputs_without_fabricated_pillars(self):
        with patch.dict(os.environ, {"MAZE_STEP_OUTCOMES": "install=failure pipeline=skipped"}):
            publish(self.run)
        outputs = (self.root / "outputs").read_text()
        self.assertIn("analysis-complete=false", outputs)
        self.assertIn("coverage-complete=false", outputs)
        self.assertIn("gate-allowed=false", outputs)
        self.assertIn("install=failure", (self.root / "summary").read_text())
        self.assertEqual(list((self.run / "reports").glob("*/report.json")), [])

    def test_named_sample_and_existing_baseline_preserve_checkout(self):
        with patch.dict(
            os.environ,
            {
                "MAZE_SAMPLE": "spring-control",
                "MAZE_TARGET": "service",
                "MAZE_BASELINE_PATH": str(self.repo / "service"),
            },
        ):
            prepare(self.run)
            invocation = Invocation.load(self.run)
            self.assertIn("spring-control", invocation.arguments)
            self.assertEqual(invocation.baseline_revision, self.revision)
            self.assertEqual(
                invocation.arguments[-2:], ["--baseline", str((self.repo / "service").resolve())]
            )
            publish(self.run)
            self.assertTrue((self.repo / "service/source.java").is_file())
            with patch.dict(os.environ, {"MAZE_BASELINE_REF": self.base}):
                with self.assertRaisesRegex(ValueError, "mutually exclusive"):
                    prepare(self.run)
            with patch.dict(os.environ, {"MAZE_SAMPLE": "../invalid"}):
                with self.assertRaisesRegex(ValueError, "sample"):
                    prepare(self.run)

    def test_failed_dependency_sync_cannot_be_hidden_by_successful_installer(self):
        executable = self.root / "uv"
        executable.write_text(
            '#!/bin/sh\necho "$1" >> "$UV_CALL_LOG"\n'
            'if [ "$1" = sync ]; then echo "dependency sync failed"; exit 9; fi\nexit 0\n'
        )
        executable.chmod(0o755)
        metadata = yaml.safe_load((PROJECT_ROOT / "action.yml").read_text())
        command = next(
            step["run"] for step in metadata["runs"]["steps"] if step.get("id") == "install"
        )
        result = subprocess.run(
            ["bash", "-e", "-o", "pipefail", "-c", command],
            env=os.environ
            | {
                "PATH": str(self.root) + os.pathsep + os.environ["PATH"],
                "MAZE_ACTION_PATH": str(PROJECT_ROOT),
                "MAZE_DIRECTORY": str(self.run),
                "MAZE_CACHE": "false",
                "UV_CALL_LOG": str(self.root / "uv-calls"),
                "UV_CACHE_DIR": str(self.root / "cache"),
            },
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.root / "uv-calls").read_text(), "sync\n")
        self.assertIn("dependency sync failed", (self.run / "reports/setup.log").read_text())

    def test_existing_baseline_generation_is_forwarded_as_a_literal_contained_file(self):
        manifest = "generation $(touch SHOULD_NOT_EXIST).json"
        selected = self.repo / "service" / manifest
        selected.write_text("{}")
        with patch.dict(
            os.environ,
            {
                "MAZE_TARGET": "service",
                "MAZE_BASELINE_PATH": str(self.repo / "service"),
                "MAZE_BASELINE_GENERATE_OPENAPI": manifest,
            },
        ):
            prepare(self.run)
        invocation = Invocation.load(self.run)
        self.assertEqual(
            invocation.arguments[-4:],
            [
                "--baseline",
                str(selected.parent.resolve()),
                "--baseline-generate-openapi",
                str(selected.resolve()),
            ],
        )
        self.assertEqual(invocation.baseline_revision, self.revision)
        self.assertFalse((self.repo / "SHOULD_NOT_EXIST").exists())

    def test_baseline_generation_requires_baseline_sources_and_a_contained_existing_file(self):
        outside = self.repo / "outside.json"
        outside.write_text("{}")
        (self.repo / "service/linked.json").symlink_to(outside)
        cases = (
            ("", "generation.json", "requires baseline sources"),
            (str(self.repo / "service"), "../outside.json", "contained baseline file"),
            (str(self.repo / "service"), "linked.json", "contained baseline file"),
            (str(self.repo / "service"), "missing.json", "contained baseline file"),
        )
        for baseline, manifest, message in cases:
            with (
                self.subTest(baseline=baseline, manifest=manifest),
                patch.dict(
                    os.environ,
                    {
                        "MAZE_TARGET": "service",
                        "MAZE_BASELINE_REF": "",
                        "MAZE_BASELINE_PATH": baseline,
                        "MAZE_BASELINE_GENERATE_OPENAPI": manifest,
                    },
                ),
            ):
                with self.assertRaisesRegex(ValueError, message):
                    prepare(self.run)
