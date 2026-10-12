"""Independent edge labels, failures and contribution accounting remain distinguishable."""

import json
import tempfile
import unittest
from pathlib import Path

from orchestrator.evaluation.manifest import (
    Detector,
    ExpectedDependency,
    ExpectedUnresolved,
    LabeledCase,
    load_manifest,
)
from orchestrator.evaluation.topology import (
    CycleEvidence,
    RecoveryCounts,
    TopologyEvaluation,
    changes_from_native,
    recovery_counts,
)


class TopologyEvaluationTests(unittest.TestCase):
    def test_edges_deduplicate_and_missing_recovery_stays_visible(self):
        ab, ba, ac = (ExpectedDependency(*pair) for pair in (("a", "b"), ("b", "a"), ("a", "c")))
        location = ExpectedUnresolved("a", "a/Peer.java", 4)
        case = LabeledCase(
            "case",
            Path("/dataset"),
            Detector.CYCLE,
            (),
            (),
            "Source oracle",
            ("spring",),
            dependencies=(ab, ba),
            unresolved=(location,),
        )
        counts = recovery_counts(case, (ab, ab, ac), ())
        self.assertEqual(counts.matched_edges, 1)
        self.assertEqual(counts.extra_edges, 1)
        self.assertEqual(counts.missed_edges, 1)
        self.assertEqual(counts.missed_unresolved, 1)
        self.assertEqual(
            recovery_counts(case, (), (), incomplete=True), RecoveryCounts(incomplete_cases=1)
        )
        self.assertEqual(recovery_counts(None, (), ()), RecoveryCounts(unlabeled_cases=1))
        self.assertEqual((counts + counts).missed_edges, 2)

    def test_finding_changes_identify_added_witness_edges_and_abstain_on_failures(self):
        ab, ba = ExpectedDependency("a", "b"), ExpectedDependency("b", "a")
        native = TopologyEvaluation((ab,), (), (), (), (), RecoveryCounts(), True)
        current = TopologyEvaluation(
            (ab, ba), (), (), (), (CycleEvidence(("a", "b"), (ab, ba)),), RecoveryCounts(), True
        )
        delta = changes_from_native(current, native)
        self.assertEqual(delta["added_edges"], [{"source": "b", "destination": "a"}])
        self.assertEqual(
            [e["present_in_native"] for e in delta["added_cycles"][0]["witness"]], [True, False]
        )
        self.assertIsNone(changes_from_native(current, None))
        failed = TopologyEvaluation((), (), (), (), (), RecoveryCounts(incomplete_cases=1), True)
        self.assertIsNone(changes_from_native(current, failed))

    def test_schema_four_requires_owned_unique_labels_and_keeps_legacy_versions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            for service in ("a", "b"):
                path = root / "source" / service
                path.mkdir(parents=True)
                (path / "pom.xml").write_text(
                    f"<project><modelVersion>4.0.0</modelVersion><artifactId>{service}</artifactId></project>"
                )
                (path / "Peer.java").write_text("interface Peer {}\n")
            (root / "source/context.json").write_text("{}")
            row = dict(
                id="case",
                target="source",
                detector="cycle",
                frameworks=["spring"],
                rationale="Source labels",
                expected_findings=[],
                expected_dependencies=[dict(source="a", destination="b")],
                expected_unresolved=[dict(source="a", file="a/Peer.java", line=1)],
                deployment_context="context.json",
            )
            manifest = root / "manifest.json"

            def save(value, version=4):
                manifest.write_text(
                    json.dumps(
                        dict(
                            schema_version=version, label_provenance="Source oracle", cases=[value]
                        )
                    )
                )

            save(row)
            case = load_manifest(manifest).cases[0]
            self.assertEqual(case.dependencies, (ExpectedDependency("a", "b"),))
            self.assertEqual(case.deployment_context, "context.json")
            for bad in (
                row | {"expected_dependencies": [dict(source="a", destination="missing")]},
                row | {"expected_dependencies": row["expected_dependencies"] * 2},
                row | {"expected_unresolved": [dict(source="a", file="b/Peer.java", line=1)]},
                row
                | {"expected_unresolved": [dict(source="a", file="../source/a/Peer.java", line=1)]},
                row | {"expected_unresolved": [dict(source="a", file="a/Peer.java", line=True)]},
                row | {"expected_unresolved": [dict(source="a", file="a/Peer.java", line=99)]},
                row | {"expected_dependencies": None},
            ):
                save(bad)
                with self.assertRaises(ValueError):
                    load_manifest(manifest)
            for version in (2, 3):
                save(row, version)
                self.assertIsNone(load_manifest(manifest).cases[0].dependencies)
            save(dict(id="old", target="source", detector="cycle", expected_issues=[]), 1)
            self.assertIsNone(load_manifest(manifest).cases[0].dependencies)
