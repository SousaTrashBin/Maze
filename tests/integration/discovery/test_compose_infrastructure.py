"""Real-scanner regression for listeners and Compose SQLite identities."""

import os
import shutil
import tempfile
import unittest
from dataclasses import replace
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.discovery.compose import read_compose
from orchestrator.core.results import AnalysisReport, ValidationResult
from orchestrator.logical_analysis.infrastructure.hardcoded_endpoints import (
    HardcodedEndpointsValidator,
)
from orchestrator.logical_analysis.infrastructure.shared_persistency import (
    SharedPersistencyValidator,
)
from orchestrator.reporting.grouping import ReportView, issue_groups
from orchestrator.reporting.terminal import TextReporter
from tests.support.environment import require_semgrep, tool_environment
from tests.support.ingestion import captured_model


class ComposeInfrastructureTests(unittest.IsolatedAsyncioTestCase):
    async def test_source_bound_python_and_routing_evidence_reaches_reports(self):
        from orchestrator.core.capabilities import CapabilityStatus

        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory)
            (root / "voucher").mkdir()
            (root / "voucher/requirements.txt").write_text("tornado\n")
            (root / "voucher/server.py").write_text(
                'import urllib.request as http\ndef call(branch):\n url = "http://orders:8080/items" if branch else "http://other:8081/items"\n http.urlopen(http.Request(url))\n'
            )
            (root / "ui").mkdir()
            (root / "ui/Dockerfile").write_text(
                "FROM nginx\nCOPY nginx.conf /etc/nginx/nginx.conf\n"
            )
            (root / "ui/nginx.conf").write_text(
                "proxy_pass http://orders:8080;\nproxy_pass http://orders:8080;\n"
            )
            (root / "pod.yaml").write_text(
                "kind: Pod\nspec: {containers: [{name: worker, image: 'registry:5000/image', env: [{name: URL, value: 'http://logging:9200'}]}]}\n"
            )
            model = await captured_model(root)
            self.assertIsNone(model.extraction_failure)
            self.assertEqual({s.root for s in model.services}, {"voucher", "ui"})
            result = await HardcodedEndpointsValidator().validate(model)
            self.assertEqual(len(result.violations), 5)
            self.assertEqual(len({v.presentation.identity for v in result.violations}), 5)
            self.assertFalse(
                any(c.file.name in {"server.py", "nginx.conf", "pod.yaml"} for c in model.calls)
            )
            self.assertTrue(
                all(c.status is CapabilityStatus.UNSUPPORTED for c in model.rest.capabilities)
            )
            self.assertTrue(result.coverage)

    async def test_repeated_endpoint_declarations_group_without_dropping_locations(self) -> None:
        require_semgrep()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory).resolve()
            for name in ("development", "production"):
                (root / f"{name}.properties").write_text("endpoint=http://10.1.2.3:9000\n")
            result = await HardcodedEndpointsValidator().validate(await captured_model(root))
            self.assertEqual(len(result.violations), 2)
            self.assertEqual(len(result.warnings), 2)
            groups = issue_groups(AnalysisReport((result,)))
            self.assertEqual(len(groups), 1)
            self.assertEqual(len(groups[0].findings), 2)
            self.assertEqual(
                {entity.value for entity in groups[0].entities if entity.label == "Source"},
                {"development.properties:1", "production.properties:1"},
            )
            (root / "other.properties").write_text("endpoint=http://10.1.2.4:9000\n")
            distinct = await HardcodedEndpointsValidator().validate(await captured_model(root))
            self.assertEqual(len(distinct.violations), 3)
            self.assertEqual(len(distinct.warnings), 3)
            self.assertEqual(
                sorted(len(group.findings) for group in issue_groups(AnalysisReport((distinct,)))),
                [1, 2],
            )

    async def test_image_fields_are_not_endpoints_but_adjacent_configuration_is(self):
        require_semgrep()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory)
            (root / "compose.yaml").write_text(
                "services:\n  app:\n    image: '10.1.2.3:5000/team/app'\n"
                "    environment:\n      ENDPOINT: http://10.1.2.3:9000/api\n"
                "  worker:\n    image: 10.1.2.3:5000/team/worker\n"
            )
            (root / "deployment.yaml").write_text(
                "apiVersion: apps/v1\nkind: Deployment\nspec:\n  template:\n    spec:\n"
                '      containers:\n      - name: app\n        "image": "10.1.2.3:5000/team/app"\n'
                "        env:\n        - name: ENDPOINT\n          value: http://localhost:9000/api\n"
            )
            result = await HardcodedEndpointsValidator().validate(await captured_model(root))
            self.assertEqual(len(result.violations), 2)
            self.assertTrue(all("image" not in f.line_content for f in result.violations))
            self.assertEqual(
                {f.file for f in result.violations}, {"compose.yaml", "deployment.yaml"}
            )

    async def test_container_image_semantics_preserve_other_image_endpoints_and_flow_siblings(self):
        require_semgrep()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory)
            (root / "application.yaml").write_text("clients:\n  image: http://10.2.3.4:9000/api\n")
            (root / "application.properties").write_text("image: http://10.2.3.4:9002/api\n")
            (root / "compose.yaml").write_text(
                'services:\n  app: {image: "10.1.2.3:5000/team/app"}\n'
                '  worker: {image: "10.1.2.3:5000/team/worker", environment: {ENDPOINT: "http://10.2.3.4:9001/api"}}\n'
            )
            (root / "deployment.yaml").write_text(
                "apiVersion: apps/v1\nkind: Deployment\nspec:\n  template:\n    spec:\n"
                '      containers:\n      - {name: app, image: "10.1.2.3:5000/team/app"}\n'
                '      - {name: worker, image: "10.1.2.3:5000/team/worker", env: [{name: ENDPOINT, value: "http://10.2.3.4:9003/api"}]}\n'
            )
            model = await captured_model(root)
            self.assertIsNone(model.extraction_failure)
            result = await HardcodedEndpointsValidator().validate(model)
            self.assertEqual(
                sorted((f.file, f.line_number) for f in result.violations),
                [
                    ("application.properties", 1),
                    ("application.yaml", 2),
                    ("compose.yaml", 3),
                    ("deployment.yaml", 8),
                ],
            )

    def test_legacy_root_services_preserve_ownership_and_source_locations(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "app").mkdir()
            (root / "docker-compose.yml").write_text(
                "app:\n"
                "  build: ./app\n"
                "  environment:\n"
                "    DATABASE: /data/store.db\n"
                '  volumes: ["./shared:/data"]\n'
                "database:\n"
                "  image: postgres:16\n"
            )
            application = read_compose(root)
            self.assertEqual(
                [(s.name, s.root) for s in application.services],
                [("app", "app"), ("database", None)],
            )
            app = application.services[0]
            self.assertEqual(app.environment, (("DATABASE", "/data/store.db"),))
            self.assertEqual(app.environment_sources[0][2].line, 4)
            self.assertIn("DATABASE: /data/store.db", app.environment_sources[0][2].content)
            declaration = app.volumes[0].declaration
            self.assertIsNotNone(declaration)
            assert declaration is not None
            self.assertEqual(declaration.line, 5)

    def test_malformed_modern_services_are_not_reinterpreted_as_legacy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            compose = root / "docker-compose.yml"
            for declaration in (
                "services: invalid\n",
                "services: [app]\n",
                "services: null\n",
                "services:\n  app: invalid\n",
                "networks: {}\napp:\n  image: app:latest\n",
                "app: {}\n",
            ):
                with self.subTest(declaration=declaration):
                    compose.write_text(declaration)
                    with self.assertRaises(ValueError):
                        read_compose(root)

    async def test_comments_healthchecks_and_self_scrapes_are_not_outbound_endpoints(self):
        require_semgrep()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory).resolve()
            (root / "compose.yml").write_text(
                "services:\n  monitor:\n    image: monitor\n"
                '    healthcheck:\n      test: ["CMD-SHELL", "curl http://localhost:3000/"]\n'
                "    environment:\n      ENDPOINT: http://10.1.2.3:9000\n"
            )
            (root / "prometheus.yml").write_text(
                "scrape_configs:\n- job_name: prometheus\n  static_configs:\n"
                "  - targets: ['localhost:9090']\n- job_name: remote\n"
                "  static_configs:\n  - targets: ['10.1.2.4:9090']\n"
            )
            (root / "logs.yaml").write_text(
                "data: |\n  # Example: 10.244.1.3:40537\n  # GET 127.0.0.1:38266\n"
            )
            from collections import Counter

            from orchestrator.core.analysis.probes import infrastructure_endpoint_lines

            parsed_files = []

            def probes(relative, text):
                parsed_files.append(relative)
                return infrastructure_endpoint_lines(relative, text)

            with patch(
                "orchestrator.pipeline.ingestion.infrastructure_endpoint_lines", side_effect=probes
            ):
                result = await HardcodedEndpointsValidator().validate(await captured_model(root))
            self.assertEqual(set(Counter(parsed_files).values()), {1})
            self.assertIn("compose.yml", parsed_files)
            self.assertIn("prometheus.yml", parsed_files)
            self.assertEqual(len(result.violations), 2)
            self.assertTrue(any("10.1.2.3" in v.line_content for v in result.violations))
            self.assertTrue(any("10.1.2.4" in v.line_content for v in result.violations))

    async def test_structural_probe_masks_preserve_siblings_and_unknown_yaml(self):
        require_semgrep()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory)
            declarations = {
                "docker-compose-monitoring.yml": 'services: {app: {healthcheck: {test: [CMD-SHELL, "curl http://127.0.0.1:9000"]}}}\n',
                "compose-extra.yaml": 'services: {app: {healthcheck: {test: "curl http://localhost:9000"}, environment: {URL: "http://10.1.2.3:9000"}}}\n',
                "mixed.yaml": 'services: {app: {healthcheck: {test: [CMD-SHELL, "curl http://localhost:9000 http://10.1.2.4:9000"]}}}\n',
                "invalid-ip.yaml": 'services: {app: {healthcheck: {test: "curl http://127.999.0.1:9000"}}}\n',
                "hostname.yaml": 'services: {app: {healthcheck: {test: "curl http://localhost:9000 http://orders:8080"}}}\n',
                "suffix.yaml": 'services: {app: {healthcheck: {test: "curl http://localhost.example:9000"}}}\n',
                "ip-suffix.yaml": 'services: {app: {healthcheck: {test: "curl http://127.0.0.1.example:9000"}}}\n',
                "symbolic.yaml": 'services: {app: {healthcheck: {test: "curl http://localhost:9000 http://${HOST}:9000"}}}\n',
                "duplicate.yaml": 'services: {app: {healthcheck: {test: "curl localhost:9000", test: "curl 127.0.0.1:9001"}}}\n',
                "invalid.yaml": 'services: {app: {healthcheck: {test: {command: "curl localhost:9000"}}}}\n',
                "malformed.yaml": "services: [localhost:9000\n",
                "alias.yaml": 'probe: &probe "curl localhost:9000"\nservices: {app: {healthcheck: {test: *probe}}}\n',
            }
            for name, content in declarations.items():
                (root / name).write_text(content)
            from orchestrator.core.analysis.probes import probe_and_syslog_lines

            self.assertEqual(
                probe_and_syslog_lines(
                    "docker-compose-monitoring.yml", declarations["docker-compose-monitoring.yml"]
                ),
                frozenset({1}),
            )
            for name in declarations.keys() - {"docker-compose-monitoring.yml"}:
                with self.subTest(file=name):
                    self.assertFalse(probe_and_syslog_lines(name, declarations[name]))
            result = await HardcodedEndpointsValidator().validate(await captured_model(root))
            self.assertEqual(
                {v.file for v in result.violations},
                declarations.keys() - {"docker-compose-monitoring.yml", "symbolic.yaml"},
            )

    async def test_syslog_masks_only_valid_compose_logging_destinations(self):
        require_semgrep()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory).resolve()
            (root / "deployment.yml").write_text("""services:
  web:
    logging:
      driver: syslog
      options:
        syslog-address: udp://10.1.2.3:514
  worker: {logging: {driver: syslog, options: {syslog-address: 'tcp+tls://localhost'}}}
  socket: {logging: {driver: syslog, options: {syslog-address: 'unix:///tmp/10.1.2.3.sock'}}}
  datagram: {logging: {driver: syslog, options: {syslog-address: 'unixgram:///tmp/10.1.2.3.sock'}}}
  sibling: {logging: {driver: syslog, options: {syslog-address: 'tcp://10.1.2.3:514'}}, environment: {URL: 'http://10.1.2.4:9000'}}
  wrong-driver: {logging: {driver: json-file, options: {syslog-address: 'udp://10.1.2.5:514'}}}
  invalid-port: {logging: {driver: syslog, options: {syslog-address: 'tcp://10.1.2.6:99999'}}}
  invalid-host: {logging: {driver: syslog, options: {syslog-address: 'tcp://10.999.2.7:514'}}}
  invalid-path: {logging: {driver: syslog, options: {syslog-address: 'tcp://10.1.2.8:514/api'}}}
  dynamic: {logging: {driver: syslog, options: {syslog-address: 'udp://$HOST:514/10.1.2.9'}}}
  lookalike: {environment: {syslog-address: 'udp://10.1.2.10:514'}}
  non-scalar: {logging: {driver: syslog, options: {syslog-address: ['tcp://10.1.2.11']}}}
logging: {driver: syslog, options: {syslog-address: 'udp://10.1.2.12:514'}}
""")
            (root / "duplicate.yml").write_text(
                "services: {web: {logging: {driver: syslog, options: "
                "{syslog-address: 'udp://10.1.2.13', syslog-address: 'tcp://10.1.2.14'}}}}\n"
            )
            (root / "alias.yml").write_text(
                "x-address: &address udp://10.1.2.15\n"
                "services: {web: {logging: {driver: syslog, options: {syslog-address: *address}}}}\n"
            )
            (root / "malformed.yml").write_text(
                "services: {web: {logging: {driver: syslog, options: "
                "{syslog-address: 'udp://10.1.2.16'}}}\n"
            )
            result = await HardcodedEndpointsValidator().validate(await captured_model(root))
            self.assertEqual(
                {(v.file, v.line_number) for v in result.violations},
                {("deployment.yml", line) for line in range(10, 19)}
                | {("duplicate.yml", 1), ("alias.yml", 1), ("malformed.yml", 1)},
            )

    async def test_image_and_syslog_masks_combine_before_checking_endpoint_siblings(self):
        require_semgrep()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory).resolve()
            (root / "compose.yml").write_text(
                "services:\n"
                "  web: {image: '10.1.2.3:5000/app', logging: {driver: syslog, options: {syslog-address: 'udp://10.1.2.4:514'}}}\n"
                "  worker: {image: '10.1.2.3:5000/app', logging: {driver: syslog, options: {syslog-address: 'udp://10.1.2.4:514'}}, environment: {URL: 'http://10.1.2.5:9000'}}\n"
            )
            result = await HardcodedEndpointsValidator().validate(await captured_model(root))
            self.assertEqual(
                [(v.file, v.line_number) for v in result.violations], [("compose.yml", 3)]
            )
            self.assertIn("http://10.1.2.5:9000", result.violations[0].line_content)

    async def test_self_identity_metadata_dev_profile_and_load_tests_are_not_endpoints(self):
        require_semgrep()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory)
            (root / "svc").mkdir()
            (root / "svc" / "build.gradle").write_text("// Static marker\n")
            (root / "compose.yml").write_text(
                "services:\n  kafka:\n    environment:\n"
                "      KAFKA_CONTROLLER_QUORUM_VOTERS: 1@localhost:9093\n"
                "      HOSTNAME_COMMAND: curl http://169.254.169.254/latest/meta-data\n"
            )
            (root / "svc" / "application.yml").write_text(
                "eureka:\n  instance:\n    hostname: localhost\n"
                "  client:\n    serviceUrl:\n      defaultZone: http://localhost:8761/eureka/\n"
            )
            (root / "svc" / "application.properties").write_text(
                "%dev.site.url=http://localhost:8080\n"
            )
            (root / "svc" / "get.hf.yml").write_text("http:\n  host: localhost:8080\n")
            result = await HardcodedEndpointsValidator().validate(await captured_model(root))
            self.assertEqual(
                [(v.file, v.line_number) for v in result.violations],
                [("svc/application.yml", 6)],
            )

    async def test_listener_exclusions_and_shared_sqlite_mounts(self) -> None:
        require_semgrep()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory)
            for name in ("training", "analysis"):
                (root / name).mkdir()
                (root / name / "build.gradle").write_text("// Static marker\n")
            (root / "control.yaml").write_text(
                "hosts: localhost\nendpoint: http://localhost:9000\n"
            )
            compose = root / "compose.yaml"
            compose.write_text("""services:
  training:
    build: ./training
    command: uvicorn main:app --host 0.0.0.0 --port 8000
    environment:
      PLATFORM_DB: /data/platform.db
    volumes: ["./shared:/data"]
  analysis:
    build: ./analysis
    command: uvicorn main:app --host=0.0.0.0 --port 8001
    environment: ["PLATFORM_DB=/data/platform.db"]
    volumes:
      - type: bind
        source: ./shared
        target: /data
""")
            endpoints = await HardcodedEndpointsValidator().validate(await captured_model(root))
            self.assertEqual(len(endpoints.violations), 1)
            self.assertEqual(endpoints.violations[0].line_number, 2)
            shared = await SharedPersistencyValidator().validate(await captured_model(root))
            self.assertEqual(len(shared.warnings), 1)
            self.assertIn("analysis, training", shared.warnings[0].line_content)
            self.assertNotIn(str(root), shared.warnings[0].issue)
            presentation = shared.warnings[0].presentation
            assert presentation is not None
            self.assertEqual({s.line for s in presentation.sources}, {6, 7, 11, 13})
            self.assertEqual({s.label for s in presentation.sources}, {"analysis", "training"})
            self.assertIn("PLATFORM_DB: /data/platform.db", presentation.sources[0].content)
            output = StringIO()
            TextReporter(view=ReportView.DETAILED).render(AnalysisReport((shared,)), stream=output)
            self.assertIn("╭─ compose.yaml:6 · training", output.getvalue())
            self.assertIn("11 │", output.getvalue())
            self.assertIn("G001", output.getvalue())
            self.assertNotIn("Captured context", output.getvalue())
            with tempfile.TemporaryDirectory() as elsewhere:
                relocated = Path(elsewhere) / "copy"
                shutil.copytree(root, relocated)
                copied = await SharedPersistencyValidator().validate(
                    await captured_model(relocated)
                )
                self.assertEqual(copied.warnings[0].issue, shared.warnings[0].issue)
            compose.write_text(
                compose.read_text().replace("source: ./shared", "source: ./different")
            )
            isolated = await SharedPersistencyValidator().validate(await captured_model(root))
            self.assertEqual(isolated.violations, ())

    async def test_connection_excerpts_redact_credentials_without_changing_findings(self) -> None:
        require_semgrep()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, tool_environment()):
            root = Path(directory)
            for name in ("consumer", "producer"):
                (root / name).mkdir()
                (root / name / "build.gradle").write_text("// Static service marker\n")
                (root / name / "application.properties").write_text(
                    "spring.datasource.url=jdbc:postgresql://alice:secret@data:5432/orders\n"
                )
            result = await SharedPersistencyValidator().validate(await captured_model(root))
            self.assertEqual(len(result.warnings), 1)
            presentation = result.warnings[0].presentation
            assert presentation is not None
            self.assertEqual(len(presentation.sources), 2)
            self.assertNotIn("alice", str(result.to_dict()))
            self.assertNotIn("secret", str(result.to_dict()))
            self.assertTrue(all("credentials redacted" in s.label for s in presentation.sources))
            output = StringIO()
            TextReporter(view=ReportView.DETAILED).render(AnalysisReport((result,)), stream=output)
            self.assertIn("application.properties:1", output.getvalue())
            self.assertNotIn("secret", output.getvalue())
            bare = ValidationResult(
                validator_name=result.validator_name,
                check_id=result.check_id,
                violations=tuple(replace(f, presentation=None) for f in result.violations),
                coverage=result.coverage,
            )
            self.assertEqual(result.violations, bare.violations)
            self.assertEqual(AnalysisReport((result,)).exit_code, AnalysisReport((bare,)).exit_code)

    async def test_ingestion_native_proto_uses_the_captured_text_inventory(self):
        from orchestrator.core.contracts.protobuf import extract_protobuf

        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            root = Path(temporary).resolve()
            app = root / "app"
            app.mkdir()
            (app / "build.gradle").write_text("// source-only marker")
            source = app / "schema.proto"
            source.write_text('syntax="proto3"; package sample; message Item { string id=1; }')
            calls = []

            def extract(target, services, **kwargs):
                self.assertIn("source_files", kwargs)
                self.assertEqual(kwargs["source_files"], {"app/schema.proto": source.read_text()})
                with (
                    patch.object(Path, "rglob", side_effect=AssertionError("Use captured paths")),
                    patch.object(
                        Path, "read_text", side_effect=AssertionError("Use captured text")
                    ),
                ):
                    result = extract_protobuf(target, services, **kwargs)
                calls.append(result)
                return result

            with patch("orchestrator.pipeline.ingestion.extract_protobuf", side_effect=extract):
                model = await captured_model(root)
            self.assertEqual(len(calls), 1)
            self.assertEqual(model.protobuf, calls[0])
            self.assertEqual(len(model.protobuf.contracts), 1)
            self.assertEqual(model.proto_declarations[0].file, "app/schema.proto")
            shutil.rmtree(root)
            self.assertEqual(model.protobuf.contracts[0].package, "sample")
