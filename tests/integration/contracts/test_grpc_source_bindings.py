"""Real JavaParser/Buf evidence distinguishes used client RPCs from server extras."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from orchestrator.core.contracts.buf import compare_buf
from orchestrator.core.discovery.services import discover_services
from orchestrator.core.java.extraction import extract_java
from orchestrator.logical_analysis.contracts.buf_compatibility import BufCompatibilityValidator
from orchestrator.pipeline.ingestion import build_application_model

PROTO = """syntax="proto3"; package schema; option java_package="wire";
message Item { string value=1; }
service Shop { rpc Used(Item) returns(Item); rpc Unused(Item) returns(Item); }
"""
CLIENT = """package example;
import io.quarkus.grpc.GrpcClient;
import jakarta.enterprise.context.ApplicationScoped;
import wire.Shop;
@ApplicationScoped class Client {
  @GrpcClient("shop") Shop shop;
  Object call() { return shop.used(null); }
}
"""
PROVIDER = """package example;
import io.quarkus.grpc.GrpcService;
import wire.Shop;
@GrpcService class Provider implements Shop {}
"""


def subject(root: Path) -> None:
    for name in ("client", "provider"):
        module = root / name
        source = module / "src/main/java/example"
        source.mkdir(parents=True)
        resources = module / "src/main/resources"
        resources.mkdir(parents=True)
        (module / "pom.xml").write_text(
            "<project><modelVersion>4.0.0</modelVersion>"
            f"<artifactId>{name}</artifactId><dependencies><dependency>"
            "<groupId>io.quarkus</groupId><artifactId>quarkus-grpc</artifactId>"
            "<version>3.32.2</version></dependency></dependencies></project>"
        )
        (source / ("Client.java" if name == "client" else "Provider.java")).write_text(
            CLIENT if name == "client" else PROVIDER
        )
        (resources / "application.properties").write_text(
            f"quarkus.application.name={name}\n"
            + ("quarkus.grpc.clients.shop.host=provider\n" if name == "client" else "")
        )
        proto = module / "src/main/proto/shop.proto"
        proto.parent.mkdir(parents=True)
        proto.write_text(PROTO)


class GrpcSourceBindingTests(unittest.IsolatedAsyncioTestCase):
    async def test_helper_keeps_direct_calls_separate_from_deadline_and_graph_facts(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            subject(root)
            java = await extract_java(root, discover_services(root))
            self.assertEqual(len(java.grpc_bindings), 2)
            client = next(b for b in java.grpc_bindings if b.role == "client")
            self.assertEqual(
                (client.service_type, client.client_name, client.limits), ("wire.Shop", "shop", ())
            )
            self.assertEqual([(c.name, c.line) for c in client.calls], [("used", 7)])
            self.assertTrue(all(c.deadline_line is None for c in client.calls))
            self.assertEqual(java.grpc_calls, ())

    async def test_object_calls_cannot_claim_an_rpc_with_the_same_name(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            subject(root)
            (root / "client/src/main/java/example/Client.java").write_text(
                CLIENT.replace("return shop.used(null);", "shop.notify(); return shop.toString();")
            )
            java = await extract_java(root, discover_services(root))
            client = next(b for b in java.grpc_bindings if b.role == "client")
            self.assertFalse(client.calls)

    async def test_only_witnessed_client_methods_are_required_and_server_extras_are_allowed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            subject(root)
            path = root / "provider/src/main/proto/shop.proto"
            path.write_text(
                PROTO.replace("rpc Unused(Item) returns(Item);", "rpc Extra(Item) returns(Item);")
            )
            model = await build_application_model(root)
            result = await BufCompatibilityValidator().validate(model)
            self.assertFalse(
                [v for v in result.violations if v.rule_id == "maze:grpc-method-retained"]
            )
            self.assertEqual(len(model.buf.source_bindings), 1)
            binding = model.buf.source_bindings[0]
            self.assertEqual(
                (binding.consumer, binding.provider, binding.rpc_service),
                ("client", "provider", "schema.Shop"),
            )
            self.assertEqual([m.name for m in binding.required], ["Used"])
            self.assertEqual(binding.required[0].file, "client/src/main/java/example/Client.java")
            self.assertGreater(binding.required[0].column, 0)
            # Bindings persist in the model; the validator needs no live captured source.
            self.assertFalse((await compare_buf(model.buf))[0])

    async def test_missing_called_method_preserves_wire_diagnostics_and_baseline_error(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            subject(root)
            path = root / "provider/src/main/proto/shop.proto"
            path.write_text(
                PROTO.replace("rpc Used(Item) returns(Item);", "").replace(
                    "string value=1", "int32 value=1"
                )
            )
            model = await build_application_model(root)
            self.assertIsNone(model.buf_failure)
            self.assertEqual(len(model.buf.source_bindings), 1)
            old_provider = next(image for image in model.buf.images if image.service == "client")
            facts = replace(model.buf, baseline_images=(replace(old_provider, service="provider"),))
            findings, _, _ = await compare_buf(facts)
            required = [v for v in findings if v.issue.startswith("Source-bound")]
            self.assertEqual(len(required), 1)
            self.assertEqual(required[0].line_number, 7)
            self.assertTrue(any(v.rule_id.startswith("maze:buf-") for v in findings if v.rule_id))
            self.assertTrue(any(v.severity.value == "ERROR" for v in findings))

    async def test_ambiguous_ownership_and_wrong_port_keep_replica_comparisons(self):
        for reason in (
            "ambiguous",
            "wrong-port",
            "lookalike",
            "unresolved-provider-client",
            "nonbean",
            "unsupported-stub",
        ):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                subject(root)
                path = root / "provider/src/main/proto/shop.proto"
                path.write_text(PROTO.replace("rpc Unused(Item) returns(Item);", ""))
                if reason == "wrong-port":
                    path = root / "client/src/main/resources/application.properties"
                    with path.open("a") as config:
                        config.write("quarkus.grpc.clients.shop.port=9001\n")
                elif reason == "ambiguous":
                    path = root / "provider/src/main/java/example/Provider.java"
                    path.write_text(
                        PROVIDER + "@GrpcService class SecondProvider implements Shop {}"
                    )
                elif reason in {"nonbean", "unsupported-stub"}:
                    path = root / "client/src/main/java/example/Client.java"
                    path.write_text(
                        CLIENT.replace("@ApplicationScoped ", "")
                        if reason == "nonbean"
                        else CLIENT.replace(
                            "import wire.Shop;", "import wire.ShopGrpc.ShopFutureStub;"
                        ).replace("Shop shop;", "ShopFutureStub shop;")
                    )
                elif reason == "unresolved-provider-client":
                    path = root / "provider/src/main/java/example/Provider.java"
                    path.write_text(
                        PROVIDER.replace(
                            "implements Shop {}",
                            'implements Shop { @io.quarkus.grpc.GrpcClient("unknown") Shop other;'
                            " Object call() { return other.used(null); } }",
                        )
                    )
                else:
                    path = root / "client/src/main/java/wire/Shop.java"
                    path.parent.mkdir()
                    path.write_text(
                        "package wire; public interface Shop { Object used(Object o); }"
                    )
                model = await build_application_model(root)
                self.assertIsNone(model.buf_failure)
                self.assertFalse(model.buf.source_bindings)
                result = await BufCompatibilityValidator().validate(model)
                self.assertTrue(
                    any("replica contract disagreement" in v.issue for v in result.violations)
                )
                self.assertTrue(any("unresolved" in gap.detail for gap in result.coverage))
