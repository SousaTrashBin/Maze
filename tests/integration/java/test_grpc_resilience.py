"""Source-only gRPC sites retain local deadline evidence and unknown protection."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.communication.http import RestExtraction
from orchestrator.core.communication.resilience import extract_resilience
from orchestrator.core.discovery.services import discover_services
from orchestrator.core.java.extraction import extract_java
from orchestrator.logical_analysis.infrastructure.client_resilience import ClientResilienceValidator
from orchestrator.pipeline.ingestion import build_application_model


class GrpcResilienceTests(unittest.IsolatedAsyncioTestCase):
    async def test_call_witness_uses_java_physical_lines_and_utf16_columns(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "pom.xml").write_text(
                "<project><modelVersion>4.0.0</modelVersion><artifactId>client</artifactId></project>"
            )
            source = root / "src/main/java/example/Client.java"
            source.parent.mkdir(parents=True)
            for marker in ("🧪", "\u2028", "\t"):
                with self.subTest(marker=marker):
                    prefix = (
                        "package example; import wire.ShopGrpc; class Client {"
                        "void call(ShopGrpc.ShopBlockingStub stub){"
                        f'String marker = "{marker}"; stub.'
                    )
                    source.write_text(prefix + "getItem(null);}}", encoding="utf-8")
                    java = await extract_java(root, discover_services(root))
                    self.assertEqual(len(java.grpc_calls), 1)
                    call = java.grpc_calls[0]
                    self.assertEqual(
                        (call.line, call.column, call.name),
                        (1, len(prefix.encode("utf-16-le")) // 2 + 1, "getItem"),
                    )

    async def test_qualified_sites_deadlines_and_unknown_protection(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "pom.xml").write_text(
                "<project><modelVersion>4.0.0</modelVersion><groupId>example</groupId>"
                "<artifactId>client</artifactId><version>1</version></project>"
            )
            source = root / "src/main/java/example/Client.java"
            source.parent.mkdir(parents=True)
            source.write_text(
                "package example;\n"
                "import wire.ShopGrpc;\nimport io.grpc.ManagedChannelBuilder;\n"
                "import java.util.concurrent.TimeUnit;\nimport io.grpc.Deadline;\n"
                "class Client {\n"
                "  private ShopGrpc.ShopBlockingStub field;\n"
                "  void calls(ShopGrpc.ShopBlockingStub stub, Object request, long duration) {\n"
                '    var channel = ManagedChannelBuilder.forAddress("service", 8080).build();\n'
                "    field = ShopGrpc.newBlockingStub(channel);\n"
                "    stub.getItem(request);\n"
                "    stub.withDeadlineAfter(2, TimeUnit.SECONDS).getItem(request);\n"
                "    final var local = stub.withDeadlineAfter(5, TimeUnit.MILLISECONDS);\n"
                "    local.getItem(request);\n"
                "    stub.withDeadlineAfter(duration, TimeUnit.SECONDS).getItem(request);\n"
                "    stub.withDeadlineAfter(0, TimeUnit.SECONDS).getItem(request);\n"
                "    stub.withDeadlineAfter(2, TimeUnit.SECONDS);\n"
                "    stub.getItem(request);\n"
                "    var changed = stub.withDeadlineAfter(2, TimeUnit.SECONDS);\n"
                "    changed = stub; changed.getItem(request);\n"
                "    stub.withDeadline(Deadline.after(2, TimeUnit.SECONDS)).getItem(request);\n"
                "    channel.shutdown().awaitTermination(5, TimeUnit.SECONDS);\n"
                "    stub.getItem(request); stub.getItem(request);\n"
                "    stub.withDeadlineAfter(2, TimeUnit.SECONDS).withDeadline(null).getItem(request);\n"
                "    stub.withDeadlineAfter(2, TimeUnit.SECONDS).withDeadlineAfter(duration, TimeUnit.SECONDS).getItem(request);\n"
                "  }\n}\n"
                "class Pretend { void call(Pretend stub) { stub.getItem(null); } }\n"
            )
            proto = (
                'syntax = "proto3"; package schema; option java_package = "wire";\n'
                "message Item {} service Shop { rpc GetItem(Item) returns (Item) {} }\n"
            )
            services = discover_services(root)
            java = await extract_java(root, services)
            facts = extract_resilience(
                root, services, java, RestExtraction(()), proto_files={"shop.proto": proto}
            )
            sites = {f.line: f for f in facts if f.framework == "grpc"}
            self.assertEqual(set(sites), {9, 10, 11, 12, 14, 15, 16, 18, 20, 21, 23, 24, 25})
            for line in (12, 14, 21):
                self.assertIs(sites[line].timeout, True)
                self.assertTrue(any(e.kind == "grpc-deadline" for e in sites[line].evidence))
            for line in (9, 10, 11, 15, 16, 18, 20, 23, 24, 25):
                self.assertIsNone(sites[line].timeout)
            self.assertTrue(all(f.circuit_breaker is None for f in facts))
            self.assertEqual(len(facts), len(sites) + 1)  # Two distinct calls on line 23.
            unknown = extract_resilience(root, services, java, RestExtraction(()))
            self.assertTrue(all(f.timeout is None for f in unknown))
            ambiguous = extract_resilience(
                root,
                services,
                java,
                RestExtraction(()),
                proto_files={"a.proto": proto, "b.proto": proto},
            )
            self.assertTrue(all(f.timeout is None for f in ambiguous))
            (root / "shop.proto").write_text(proto)
            model = await build_application_model(root)
            self.assertEqual(model.resilience, facts)
            self.assertFalse(model.ingestion_failures)
            self.assertFalse(list(root.rglob("*.class")))
            shutil.rmtree(root)
            with patch.object(Path, "open", side_effect=AssertionError("model-only")):
                report = await ClientResilienceValidator().validate(model)
            self.assertFalse(report.violations)
            identities = {(c.file, c.line, c.column, c.call_name) for c in report.coverage}
            for fact in facts:
                self.assertIn((fact.file, fact.line, fact.column, fact.operation), identities)

    async def test_shadowed_names_and_source_stubs_do_not_prove_framework_calls(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "pom.xml").write_text(
                "<project><modelVersion>4.0.0</modelVersion><artifactId>client</artifactId></project>"
            )
            source = root / "src/main/java/example/Client.java"
            source.parent.mkdir(parents=True)
            source.write_text(
                "package example; import wire.ShopGrpc; import java.util.concurrent.TimeUnit;\n"
                "class Client {\n"
                "void fake(Pretend ShopGrpc) { ShopGrpc.newBlockingStub(null).getItem(null); }\n"
                "void real(wire.ShopGrpc.ShopBlockingStub stub, Pretend TimeUnit) {\n"
                "stub.withDeadlineAfter(2, TimeUnit.SECONDS).getItem(null);\n"
                "}\n}\nclass Pretend { Object SECONDS; }\n"
            )
            services = discover_services(root)
            java = await extract_java(root, services)
            self.assertFalse(any(c.kind.value == "stub" for c in java.grpc_calls))
            proto = 'syntax="proto3";package wire;message Item{}service Shop{rpc GetItem(Item)returns(Item);}'
            facts = extract_resilience(
                root, services, java, RestExtraction(()), proto_files={"shop.proto": proto}
            )
            self.assertEqual(len(facts), 1)
            self.assertIsNone(facts[0].timeout)
            local = root / "src/main/java/wire/ShopGrpc.java"
            local.parent.mkdir()
            local.write_text(
                "package wire; public class ShopGrpc { public class ShopBlockingStub {} }"
            )
            java = await extract_java(root, services)
            self.assertFalse(java.grpc_calls)

    async def test_shared_source_wrapper_is_not_a_generated_grpc_stub(self):
        from orchestrator.core.discovery.services import Service
        from orchestrator.core.java.inputs import JavaAnalysisInputs, input_identity

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            paths = {
                "app/src/main/java/example/Client.java": (
                    "package example;import wire.ShopGrpc;class Client {"
                    "void call(ShopGrpc.ShopBlockingStub stub){"
                    "stub.getItem(null);ShopGrpc.newBlockingStub(null).getItem(null);}}"
                ),
                "library/src/main/java/wire/ShopGrpc.java": (
                    "package wire;public class ShopGrpc {"
                    "public static ShopBlockingStub newBlockingStub(Object channel){return null;}"
                    "public static class ShopBlockingStub {public void getItem(Object request){}}}"
                ),
            }
            for name, text in paths.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
            owned, shared = paths
            inputs = JavaAnalysisInputs(
                "app",
                ("app/src/main/java", "library/src/main/java"),
                (input_identity(root, owned),),
                (input_identity(root, shared),),
            )
            java = await extract_java(root, (Service("app", "app"),), (inputs,))
            self.assertFalse(java.grpc_calls)
