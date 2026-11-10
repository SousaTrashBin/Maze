"""Health declarations retain selected container and image inheritance uncertainty."""

import tempfile
import unittest
from pathlib import Path

from orchestrator.core.discovery.compose import read_compose
from orchestrator.core.discovery.dockerfile import read_dockerfile
from orchestrator.core.discovery.health import HealthState


class HealthExtractionTests(unittest.TestCase):
    def test_dockerfile_final_stage_inheritance_and_disable(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            file = root / "Dockerfile"
            for text, expected in (
                ("FROM scratch\n", HealthState.ABSENT),
                ("FROM external\n", HealthState.UNKNOWN),
                ("FROM external\nHEALTHCHECK CMD echo SECRET_CANARY\n", HealthState.DECLARED),
                ("FROM external\nHEALTHCHECK NONE\n", HealthState.DISABLED),
                ("FROM scratch AS base\nHEALTHCHECK CMD true\nFROM base\n", HealthState.DECLARED),
                ("FROM scratch AS base\nHEALTHCHECK CMD true\nFROM scratch\n", HealthState.ABSENT),
                (
                    "FROM scratch AS base\nHEALTHCHECK CMD true\nFROM base\nHEALTHCHECK NONE\n",
                    HealthState.DISABLED,
                ),
                ("FROM scratch\nHEALTHCHECK CMD\n", HealthState.UNKNOWN),
            ):
                with self.subTest(text=text):
                    file.write_text(text)
                    fact = read_dockerfile(root, file).health
                    self.assertEqual(fact.state, expected)
                    self.assertNotIn("SECRET_CANARY", str(fact))

    def test_compose_override_merges_health_fields_and_replaces_test(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "Dockerfile").write_text("FROM scratch\nHEALTHCHECK CMD true\n")
            (root / "compose.yaml").write_text(
                "services:\n  app:\n    build: .\n    healthcheck:\n      test: [CMD, echo, SECRET_CANARY]\n      interval: 5s\n"
            )
            override = root / "compose.override.yaml"
            for value, expected in (
                ("{timeout: 2s}", HealthState.DECLARED),
                ("{test: [NONE]}", HealthState.DISABLED),
                ("{disable: true}", HealthState.DISABLED),
                ("{test: [CMD, true]}", HealthState.UNKNOWN),
                ('{test: "${MAZE_HEALTH_UNSET_FOR_TEST}"}', HealthState.UNKNOWN),
            ):
                with self.subTest(value=value):
                    override.write_text("services: {app: {healthcheck: " + value + "}}")
                    fact = read_compose(root).services[0].health
                    self.assertEqual(fact.state, expected)
                    self.assertNotIn("SECRET_CANARY", str(fact))

    def test_kubernetes_probe_kinds_do_not_borrow_from_sidecar(self):
        from orchestrator.core.discovery.kubernetes import read_kubernetes

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "app.yaml").write_text("""apiVersion: v1
kind: Pod
metadata: {name: app}
spec:
  containers:
    - name: app
      image: example/app
      readinessProbe: {httpGet: {path: /ready, port: 8080}}
      startupProbe: {exec: {command: []}}
    - name: sidecar
      image: example/sidecar
      livenessProbe: {exec: {command: [echo, SECRET_CANARY]}}
""")
            workloads = {w.container: w for w in read_kubernetes(root).workloads}
            app = {p.kind: p.state for p in workloads["app"].health}
            self.assertEqual(
                app,
                {
                    "livenessProbe": HealthState.ABSENT,
                    "readinessProbe": HealthState.DECLARED,
                    "startupProbe": HealthState.UNKNOWN,
                },
            )
            self.assertEqual(workloads["sidecar"].health[0].state, HealthState.DECLARED)
            self.assertNotIn("SECRET_CANARY", str(workloads["sidecar"].health))

    def test_malformed_health_commands_abstain_and_inherited_base_is_unknown(self):
        from orchestrator.core.discovery.health import HealthCheck, compose_health

        for value in ({"test": [["CMD"], "value"]}, {"test": []}, {"disable": "false"}, None):
            self.assertEqual(
                compose_health(value, HealthCheck(), "compose.yaml").state, HealthState.UNKNOWN
            )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            file = root / "Dockerfile"
            for instruction in (
                "HEALTHCHECK CMD [",
                "HEALTHCHECK CMD []",
                'HEALTHCHECK CMD ["echo", 1]',
            ):
                file.write_text("FROM scratch\n" + instruction + "\n")
                self.assertEqual(read_dockerfile(root, file).health.state, HealthState.UNKNOWN)

    def test_decisive_override_discards_shadowed_interpolation_uncertainty(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "Dockerfile").write_text("FROM scratch\n")
            (root / "compose.yaml").write_text(
                'services: {app: {build: ., healthcheck: {test: "${MAZE_HEALTH_UNSET_FOR_TEST}"}}}'
            )
            override = root / "compose.override.yaml"
            for health, expected in (
                ("{disable: true}", HealthState.DISABLED),
                ("{test: [NONE]}", HealthState.DISABLED),
                ('{test: [CMD, "echo", "safe"]}', HealthState.DECLARED),
                ("{timeout: 2s}", HealthState.UNKNOWN),
            ):
                with self.subTest(health=health):
                    override.write_text("services: {app: {healthcheck: " + health + "}}")
                    self.assertEqual(read_compose(root).services[0].health.state, expected)
