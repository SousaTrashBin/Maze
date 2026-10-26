"""Runtime pilot inputs and execution evidence must fail closed."""

import copy
import json
import tempfile
import unittest
from pathlib import Path

from orchestrator.evaluation.runtime.pilot import load_cases, verify_experiment
from tests.support.paths import PROJECT_ROOT


class PilotBoundaryTests(unittest.TestCase):
    def test_case_paths_and_commands_are_validated_before_execution(self):
        value = json.loads((PROJECT_ROOT / "tests/fixtures/runtime/manifest.json").read_text())
        value["cases"] = [value["cases"][0]]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "spring").mkdir()
            path = root / "manifest.json"
            path.write_text(json.dumps(value))
            self.assertEqual(len(load_cases(path)[0]), 1)
            for field, invalid in (
                ("id", "../escape"),
                ("id", "/escape"),
                ("build", "mvn"),
                ("base_url", "http://external.invalid:18081"),
            ):
                changed = copy.deepcopy(value)
                changed["cases"][0][field] = invalid
                path.write_text(json.dumps(changed))
                with self.subTest(field=field, invalid=invalid), self.assertRaises(ValueError):
                    load_cases(path)

    def test_generated_experiment_requires_matching_executed_run(self):
        evidence = dict(
            schema_version=2,
            execution_requested=True,
            seed=42,
            repetitions=1,
            source_fingerprint="a" * 64,
            base_url="http://127.0.0.1:18081",
            runs=[dict(run=1, status="passed", exit_code=0)],
            admissibility=dict(status="unavailable", reason="Deployment identity is unverified."),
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
            deployment=dict(status="unavailable", reason="External deployment is unverified."),
        )
        self.assertEqual(
            verify_experiment(evidence, "a" * 64, 42, evidence["base_url"], 0), "passed"
        )
        for field, value in (
            ("runs", []),
            ("runs", evidence["runs"] * 2),
            ("seed", 43),
            ("source_fingerprint", "b" * 64),
            ("execution_requested", False),
            ("runs", [dict(run=1, status="unknown", exit_code=0)]),
            ("schema_version", 1),
            ("admissibility", dict(status="mismatch", reason="Source changed.")),
            ("admissibility", None),
            ("checkout", None),
            ("checkout_after", None),
            ("deployment", None),
            ("checkout", dict(status="verified")),
            ("checkout", evidence["checkout"] | {"dirty": False}),
            ("checkout_after", evidence["checkout_after"] | {"status": "mismatch"}),
            ("deployment", dict(status="unavailable", reason=None)),
            ("deployment", dict(status="mismatch", reason="Wrong deployment.")),
            ("admissibility", dict(status="verified", reason=None)),
        ):
            changed = evidence | {field: value}
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                verify_experiment(changed, "a" * 64, 42, evidence["base_url"], 0)
        with self.assertRaises(ValueError):
            verify_experiment(evidence, "a" * 64, 42, evidence["base_url"], 1)
