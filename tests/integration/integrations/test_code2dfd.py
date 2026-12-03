"""Exercise the installed research engine and captured models with real scanners."""

import asyncio
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.discovery.services import Service, discover_services
from orchestrator.core.integrations.code2dfd import extract_code2dfd, parse_engine_output
from orchestrator.core.source import source_identity as fingerprint
from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.toolchain import run_tool, tool_command
from orchestrator.pipeline.analysis import analyze
from orchestrator.pipeline.ingestion import build_application_model as prepare
from orchestrator.pipeline.models import Pillar
from tests.support.applications import code2dfd_subject as subject
from tests.support.environment import require_semgrep, tool_environment


class Code2DFDIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_server_with_different_deployment_images_does_not_stop_extraction(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for name, text in (
                ("docker/prometheus/Dockerfile", "FROM prom/prometheus:v3.16.0\n"),
                ("charts/app/values.yaml", "image: docker.io/prom/prometheus:v3.1.0\n"),
            ):
                (root / name).parent.mkdir(parents=True)
                (root / name).write_text(text)
            payload = json.loads(await run_tool("code2dfd", "--target", str(root), cwd=root.parent))
            self.assertEqual([n["name"] for n in payload["nodes"]].count("prometheus_server"), 1)

    async def test_database_flow_removal_preserves_direction_and_source_witness(self):
        script = """
import json, sys
sys.path.insert(0, sys.argv[1])
from technology_specific_extractors.database_connections.dbc_entry import check_properties
from output_generators import traceability
microservices = {
    0: {"name": "app", "properties": [["datasource_url", "jdbc:postgresql://database/app", ["app/application.properties", 4, [1, 48]]]]},
    1: {"name": "database", "properties": []},
}
existing = {0: {"sender": "app", "receiver": "database", "stereotype_instances": ["jdbc"]}}
traceability.traceability = {"nodes": {}, "edges": {}}
services, flows, _ = check_properties(microservices, existing, {})
print(json.dumps({"database_type": services[1]["type"], "flows": [{"sender": flow["sender"], "receiver": flow["receiver"]} for flow in flows.values()], "witnesses": traceability.traceability["edges"]["database -> app"]["locations"]}))
"""
        command = tool_command("code2dfd")
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            script,
            str(Path(command[-1]).parent),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()
        self.assertEqual(process.returncode, 0, stderr.decode())
        result = json.loads(stdout)
        self.assertEqual(result["database_type"], "database_component")
        self.assertEqual(result["flows"], [{"sender": "database", "receiver": "app"}])
        self.assertEqual(
            result["witnesses"],
            [{"file": "app/application.properties", "line": 4, "span": "[1, 48]"}],
        )

    async def test_same_root_nginx_recipes_keep_distinct_source_witnesses(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            subject(root)
            (root / "docker-compose.yml").write_text("services: {}\n")
            frontend = root / "frontend"
            frontend.mkdir()
            (frontend / "package.json").write_text('{"name":"frontend"}')
            recipes = {"Dockerfile", "Dockerfile.dev"}
            for recipe in recipes:
                (frontend / recipe).write_text("FROM nginx:stable-alpine\n")
            facts = await extract_code2dfd(root, discover_services(root))
            nodes = [n for n in facts.nodes if n.root == "frontend"]
            self.assertEqual({n.file for n in nodes}, {f"frontend/{r}" for r in recipes})
            self.assertEqual(len(nodes), 2)
            self.assertTrue(all(n.service == "frontend" for n in nodes))

    async def test_same_named_nginx_nodes_keep_distinct_docker_ownership(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            subject(root)
            (root / "docker-compose.yml").write_text("services: {}\n")
            for name in ("frontend-a", "frontend-b"):
                directory = root / name
                directory.mkdir()
                filename = "Dockerfile" if name == "frontend-a" else "Dockerfile.frontend"
                (directory / filename).write_text("FROM nginx:stable-alpine\n")
                if name == "frontend-b":
                    (directory / "Dockerfile").write_text("FROM busybox\n")
                (directory / "package.json").write_text(json.dumps({"name": name}))
            facts = await extract_code2dfd(root, discover_services(root))
            nodes = [node for node in facts.nodes if node.name == "web-app"]
            self.assertEqual({node.root for node in nodes}, {"frontend-a", "frontend-b"})
            self.assertEqual(len(nodes), 2)
            for node in nodes:
                self.assertEqual(node.service, node.root)
                filename = "Dockerfile" if node.root == "frontend-a" else "Dockerfile.frontend"
                self.assertEqual(node.file, f"{node.root}/{filename}")

    async def test_mapping_paths_ignore_quoted_comments_in_both_producers(self):
        command = tool_command("code2dfd")
        script = """
import json, sys
sys.path.insert(0, sys.argv[1])
from technology_specific_extractors.resttemplate.rst_entry import extract_endpoint_part as rest
from technology_specific_extractors.spring_oauth.soa_entry import extract_endpoint_part as oauth
rows = json.loads(sys.argv[2])
print(json.dumps([[parse(line) for line in rows] for parse in (rest, oauth)]))
"""
        rows = [
            '@GetMapping // path "/wrong"',
            '@GetMapping /* value="/wrong" */',
            '@GetMapping("/right") // path "/wrong"',
            '@GetMapping(path="/right", produces="application/json")',
            '@GetMapping(value="/right")',
        ]
        process = await asyncio.create_subprocess_exec(
            *command[:-1],
            "-c",
            script,
            str(Path(command[-1]).parent),
            json.dumps(rows),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()
        self.assertEqual(process.returncode, 0, stderr.decode())
        self.assertEqual(json.loads(stdout), [["", "", "/right", "/right", "/right"]] * 2)

    async def test_mapping_comments_preserve_class_path_and_http_witness(self):
        from tests.support.paths import FIXTURES

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            shutil.copytree(FIXTURES / "microservices", root, dirs_exist_ok=True)
            controller = root / "payments/src/main/java/Routes.java"
            controller.write_text(
                "import org.springframework.web.bind.annotation.*;\n"
                '@RestController\n@RequestMapping("/api/v1/items")\nclass Routes {\n'
                "@PreAuthorize(\"hasRole('USER')\")\n"
                "@GetMapping // MAP operation responsibility: Retrieval Operation\n"
                'String get() { return "ok"; }\n}\n'
            )
            client = "orders/src/main/java/CommentClient.java"
            (root / client).write_text(
                "import org.springframework.web.client.RestTemplate;\n"
                "class CommentClient { void call(RestTemplate restTemplate) {\n"
                'restTemplate.getForObject("http://payments/api/v1/items", String.class);\n'
                "} }\n"
            )
            before = fingerprint(root)
            facts = await extract_code2dfd(root, discover_services(root))
            witnesses = {
                (w.file, w.line)
                for flow in facts.flows
                if flow.source == "orders" and flow.destination == "payments"
                for w in flow.locations
            }
            self.assertIn((client, 3), witnesses)
            self.assertEqual(fingerprint(root), before)

    async def test_real_engine_enriches_graph_and_survives_source_removal(self):
        require_semgrep()
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            base = Path(temporary).resolve()
            target = base / "source"
            subject(target)
            before = fingerprint(target)
            responses = []

            async def record_engine(*args, **kwargs):
                output = await run_tool(*args, **kwargs)
                responses.append(output)
                return output

            with patch(
                "orchestrator.core.integrations.code2dfd.run_tool", side_effect=record_engine
            ):
                prepared = await prepare(target)
            facts = prepared.architecture
            assert facts is not None
            imported = [c for c in prepared.calls if c.check_id == "code2dfd.http"]
            self.assertEqual(
                {(c.source, c.destination) for c in imported},
                {("consumer", "provider"), ("provider", "consumer")},
            )
            self.assertEqual({c.line for c in imported}, {3})
            self.assertNotIn("http://", json.dumps(facts.to_dict()))
            self.assertEqual(fingerprint(target), before)
            self.assertTrue(facts.coverage)
            self.assertEqual(len(responses), 1)
            protocol = json.loads(responses[0])
            self.assertEqual(
                parse_engine_output(
                    protocol,
                    target,
                    prepared.services,
                    facts.source_fingerprint,
                    facts.context_fingerprint,
                ),
                facts,
            )
            for key, value in (("evidence_id", "0" * 64), ("file", "../foreign.java")):
                with self.subTest(forged=key):
                    forged = json.loads(json.dumps(protocol))
                    location = next(w for flow in forged["flows"] for w in flow["locations"])
                    location[key] = value
                    with self.assertRaises(ValueError):
                        parse_engine_output(
                            forged,
                            target,
                            prepared.services,
                            facts.source_fingerprint,
                            facts.context_fingerprint,
                        )
            expected = await analyze(prepared, Pillar.LOGICAL)
            shutil.rmtree(target)
            self.assertFalse(target.exists())
            with patch(
                "orchestrator.core.communication.topology.extract_code2dfd",
                side_effect=AssertionError("Saved facts must not rerun the engine"),
            ):
                report = await analyze(prepared, Pillar.LOGICAL)
            self.assertEqual(report.to_dict(), expected.to_dict())
            assert report.analysis is not None
            self.assertTrue(
                any(
                    r.check_id == "graph.cyclic_dependency" and r.violations
                    for r in report.analysis.results
                )
            )

    async def test_parallel_resttemplate_routes_preserve_all_source_witnesses(self):
        from tests.support.paths import FIXTURES

        with (
            tempfile.TemporaryDirectory(prefix="maze-flows-") as temporary,
            patch.dict(os.environ, tool_environment()),
        ):
            target = Path(temporary).resolve() / "source"
            shutil.copytree(FIXTURES / "microservices", target)
            (target / "payments/src/main/java/Routes.java").write_text(
                '@RestController\n@RequestMapping("/api/v1")\nclass Routes {\n'
                '@GetMapping("/first")\nString first() { return "first"; }\n'
                '@GetMapping("/second")\nString second() { return "second"; }\n}\n'
            )
            sources = set()
            for name, route in (("FirstClient", "first"), ("SecondClient", "second")):
                client = f"orders/src/main/java/{name}.java"
                (target / client).write_text(
                    "import org.springframework.web.client.RestTemplate;\n"
                    f"class {name} {{ void call(RestTemplate restTemplate) {{\n"
                    "restTemplate.getForObject(\n"
                    f'"http://payments/api/v1/{route}", String.class);\n}} }}\n'
                )
                sources.add((client, 3))
            before = fingerprint(target)
            facts = await extract_code2dfd(target, discover_services(target))
            witnesses = {
                (w.file, w.line)
                for flow in facts.flows
                if flow.source == "orders" and flow.destination == "payments"
                for w in flow.locations
            }
            self.assertTrue(sources <= witnesses, witnesses)
            self.assertEqual(fingerprint(target), before)

            (target / "orders/src/main/java/SecondClient.java").unlink()
            client = target / "orders/src/main/java/FirstClient.java"
            client.write_text(
                "import org.springframework.web.client.RestTemplate;\n"
                "class FirstClient { void call(RestTemplate restTemplate) {\n"
                'restTemplate.getForObject(\n"http://payments/api/v1/first", String.class);\n'
                'restTemplate.getForObject(\n"http://payments/api/v1/second", String.class);\n'
                "} }\n"
            )
            command = tool_command("code2dfd")
            script = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import maze_headless
original = maze_headless.DFD_extraction
raw = []
def record(**kwargs):
    result = original(**kwargs)
    raw.extend(result[1].values())
    return result
maze_headless.DFD_extraction = record
maze_headless.analyze(Path(sys.argv[2]))
print(json.dumps([flow for flow in raw
                 if flow['sender'] == 'orders' and flow['receiver'] == 'payments']))
"""
            before = fingerprint(target)
            process = await asyncio.create_subprocess_exec(
                *command[:-1],
                "-c",
                script,
                str(Path(command[-1]).parent),
                str(target),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await process.communicate()
            self.assertEqual(process.returncode, 0, stderr.decode())
            flows = json.loads(stdout)
            self.assertEqual(len(flows), 1)
            self.assertIn("tagged_values", flows[0], flows)
            endpoints = {value for name, value in flows[0]["tagged_values"] if name == "Endpoint"}
            self.assertTrue({"/api/v1/first", "/api/v1/second"} <= endpoints, endpoints)
            self.assertEqual(fingerprint(target), before)

    async def test_engine_failure_and_timeout_are_not_clean_scans(self):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary).resolve()
            (target / "pom.xml").write_text("<project>")
            with self.assertRaises(ScanError):
                await extract_code2dfd(target, (Service("app", "."),))
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary).resolve()
            subject(target)
            with patch("orchestrator.core.tooling.toolchain.TIMEOUT_SECONDS", 0.001):
                with self.assertRaises(TimeoutError):
                    await extract_code2dfd(target, discover_services(target))
            task = asyncio.create_task(extract_code2dfd(target, discover_services(target)))
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

    async def test_parallel_witnesses_survive_source_removal_with_and_without_context(self):
        require_semgrep()
        from tests.support.paths import PROJECT_ROOT

        corpus = PROJECT_ROOT / "tests/fixtures/labeled/topology"
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, tool_environment()):
            base = Path(temporary).resolve()
            for selected in (False, True):
                with self.subTest(selected=selected):
                    root = base / ("selected" if selected else "source-only")
                    shutil.copytree(corpus / "spring-parallel", root)
                    before = fingerprint(root)
                    model = await prepare(
                        root, deployment_context=Path("context.json") if selected else None
                    )
                    facts = model.architecture
                    assert facts is not None
                    self.assertEqual(
                        facts.context_fingerprint,
                        model.deployment.fingerprint if selected else None,
                    )
                    witnesses = {
                        w.file
                        for f in facts.flows
                        if f.source == "a" and f.destination == "b"
                        for w in f.locations
                    }
                    self.assertEqual(
                        witnesses,
                        {
                            "a/src/main/java/sample/Peer.java",
                            "a/src/main/java/sample/AnotherPeer.java",
                        },
                    )
                    imported = {
                        c.file.as_posix()
                        for c in model.calls
                        if c.check_id == "code2dfd.http" and c.source == "a"
                    }
                    self.assertEqual(imported, witnesses)
                    self.assertEqual(fingerprint(root), before)
                    expected = await analyze(model, Pillar.LOGICAL)
                    shutil.rmtree(root)
                    self.assertFalse(root.exists())
                    with patch(
                        "orchestrator.core.communication.topology.extract_code2dfd",
                        side_effect=AssertionError("Source extraction ended"),
                    ):
                        report = await analyze(model, Pillar.LOGICAL)
                    self.assertEqual(report.to_dict(), expected.to_dict())
