"""Inherited client declarations retain their actual source and uncertainty."""

import unittest

from orchestrator.core.communication.http import rest_facts
from tests.support.applications import microservices


class InheritedClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_source_parent_method_keeps_location_payload_and_child_binding(self):
        with microservices() as target:
            java = target / "orders/src/main/java/example"
            java.mkdir()
            parent = java / "BaseApi.java"
            parent.write_text(
                'package example;\nimport org.springframework.web.bind.annotation.GetMapping;\npublic interface BaseApi {\n  @GetMapping("/items") String items();\n}\n'
            )
            (java / "Client.java").write_text(
                'package example;\nimport org.springframework.cloud.openfeign.FeignClient;\n@FeignClient(name="payments", path="/api")\ninterface Client extends BaseApi {}\n'
            )
            extraction = await rest_facts(target)
            calls = [op for op in extraction.operations if op.file.endswith("BaseApi.java")]
            self.assertEqual(len(calls), 1)
            self.assertEqual(
                (calls[0].source, calls[0].destination, calls[0].path),
                ("orders", "payments", "/api/items"),
            )
            self.assertEqual(calls[0].line, 4)
            self.assertTrue(calls[0].request_body_known)
            self.assertFalse(calls[0].request_present)
            self.assertEqual(calls[0].response_type, "java.lang.String")
            self.assertTrue(any("inherited" in gap.detail.lower() for gap in extraction.coverage))
            self.assertTrue(calls[0].routing_sources)
            self.assertTrue(
                all(source.file == calls[0].file for source in calls[0].routing_sources)
            )

    async def test_override_and_ambiguous_diamond_do_not_admit_parent_routes(self):
        with microservices() as target:
            java = target / "orders/src/main/java/example"
            java.mkdir()
            for name, route in (("First", "/first"), ("Second", "/second")):
                (java / f"{name}.java").write_text(
                    f'package example;\nimport org.springframework.web.bind.annotation.GetMapping;\ninterface {name} {{ @GetMapping("{route}") String items(); }}\n'
                )
            child = java / "Client.java"
            child.write_text(
                'package example;\n@org.springframework.cloud.openfeign.FeignClient(name="payments")\ninterface Client extends First, Second {}\n'
            )
            extraction = await rest_facts(target)
            self.assertFalse(
                any(op.file.endswith(("First.java", "Second.java")) for op in extraction.operations)
            )
            self.assertTrue(any("inherited" in gap.detail.lower() for gap in extraction.coverage))
            child.write_text(
                'package example;\nimport org.springframework.web.bind.annotation.GetMapping;\n@org.springframework.cloud.openfeign.FeignClient(name="payments")\ninterface Client extends First, Second { @Override @GetMapping("/override") String items(); }\n'
            )
            extraction = await rest_facts(target)
            calls = [op for op in extraction.operations if op.file.endswith("example/Client.java")]
            self.assertEqual([op.path for op in calls], ["/override"])
            self.assertFalse(
                any(op.file.endswith(("First.java", "Second.java")) for op in extraction.operations)
            )

    async def test_quarkus_parent_uses_child_configuration(self):
        with microservices() as target:
            java = target / "orders/src/main/java/example"
            java.mkdir()
            (java / "BaseApi.java").write_text(
                'package example;\nimport jakarta.ws.rs.GET;\nimport jakarta.ws.rs.Path;\ninterface BaseApi { @GET @Path("/items") String items(); }\n'
            )
            (java / "Client.java").write_text(
                'package example;\nimport org.eclipse.microprofile.rest.client.inject.RegisterRestClient;\n@RegisterRestClient(configKey="peer") interface Client extends BaseApi {}\n'
            )
            (target / "orders/src/main/resources/application.properties").write_text(
                "quarkus.rest-client.peer.url=http://payments/api\n"
            )
            extraction = await rest_facts(target)
            calls = [op for op in extraction.operations if op.file.endswith("BaseApi.java")]
            self.assertEqual(len(calls), 1)
            self.assertEqual((calls[0].destination, calls[0].path), ("payments", "/api/items"))

    async def test_unresolved_and_class_routing_ancestry_stays_unknown(self):
        with microservices() as target:
            java = target / "orders/src/main/java/example"
            java.mkdir()
            child = java / "Client.java"
            child.write_text(
                'package example;\n@org.springframework.cloud.openfeign.FeignClient(name="payments")\ninterface Client extends MissingApi {}\n'
            )
            extraction = await rest_facts(target)
            self.assertFalse(
                any(op.file.endswith("example/Client.java") for op in extraction.operations)
            )
            self.assertTrue(any("inherited" in gap.detail.lower() for gap in extraction.coverage))
            (java / "MissingApi.java").write_text(
                'package example;\nimport org.springframework.web.bind.annotation.GetMapping;\nimport org.springframework.web.bind.annotation.RequestMapping;\n@RequestMapping("/parent") interface MissingApi { @GetMapping("/items") String items(); }\n'
            )
            extraction = await rest_facts(target)
            self.assertFalse(
                any(op.file.endswith("MissingApi.java") for op in extraction.operations)
            )
            self.assertTrue(any("inherited" in gap.detail.lower() for gap in extraction.coverage))

    async def test_unsubstituted_generic_parent_payload_does_not_become_concrete(self):
        with microservices() as target:
            java = target / "orders/src/main/java/example"
            java.mkdir()
            (java / "BaseApi.java").write_text(
                'package example;\nimport org.springframework.web.bind.annotation.GetMapping;\ninterface BaseApi<T> { @GetMapping("/items") T items(); }\n'
            )
            (java / "Client.java").write_text(
                'package example;\n@org.springframework.cloud.openfeign.FeignClient(name="payments")\ninterface Client extends BaseApi<String> {}\n'
            )
            extraction = await rest_facts(target)
            calls = [op for op in extraction.operations if op.file.endswith("BaseApi.java")]
            self.assertEqual(len(calls), 1)
            self.assertTrue(calls[0].response_type.startswith("?"))
            self.assertTrue(
                any("generic substitution" in gap.detail.lower() for gap in extraction.coverage)
            )

    async def test_equivalent_registrations_keep_bindings_without_duplicate_operations(self):
        with microservices() as target:
            java = target / "orders/src/main/java/example"
            java.mkdir()
            (java / "BaseApi.java").write_text(
                'package example;\nimport org.springframework.web.bind.annotation.GetMapping;\ninterface BaseApi { @GetMapping("/items") String items(); }\n'
            )
            for name in ("First", "Second"):
                (java / f"{name}.java").write_text(
                    f'package example;\n@org.springframework.cloud.openfeign.FeignClient(name="payments")\ninterface {name} extends BaseApi {{}}\n'
                )
            extraction = await rest_facts(target)
            self.assertEqual(
                len([op for op in extraction.operations if op.file.endswith("BaseApi.java")]), 1
            )
            self.assertEqual(len([c for c in extraction.clients if "/example/" in c.file]), 2)

    async def test_captured_parent_evidence_survives_child_mutation_and_source_removal(self):
        import shutil

        from orchestrator.pipeline.analysis import analyze
        from orchestrator.pipeline.ingestion import build_application_model
        from orchestrator.pipeline.models import Pillar

        with microservices() as target:
            java = target / "orders/src/main/java/example"
            java.mkdir()
            (java / "BaseApi.java").write_text(
                'package example;\nimport org.springframework.web.bind.annotation.GetMapping;\ninterface BaseApi { @GetMapping("/items") String items(); }\n'
            )
            (java / "Client.java").write_text(
                'package example;\n@org.springframework.cloud.openfeign.FeignClient(name="payments")\ninterface Client extends BaseApi {}\n'
            )
            model = await build_application_model(target)
            parent_calls = tuple(
                op for op in model.rest.operations if op.file.endswith("BaseApi.java")
            )
            self.assertEqual(len(parent_calls), 1)
            self.assertEqual(
                (parent_calls[0].source, parent_calls[0].destination, parent_calls[0].path),
                ("orders", "payments", "/items"),
            )
            expected = (await analyze(model, Pillar.LOGICAL)).to_dict()
            child = java / "Client.java"
            child.write_text(child.read_text().replace("extends BaseApi", "extends MissingApi"))
            changed = await build_application_model(target)
            self.assertFalse(
                any(op.file.endswith("BaseApi.java") for op in changed.rest.operations)
            )
            self.assertTrue(
                any("unresolved" in gap.detail.lower() for gap in changed.rest.coverage)
            )
            shutil.rmtree(target)
            self.assertEqual((await analyze(model, Pillar.LOGICAL)).to_dict(), expected)
            self.assertEqual(
                tuple(op for op in model.rest.operations if op.file.endswith("BaseApi.java")),
                parent_calls,
            )

    async def test_unknown_sibling_ancestor_cannot_establish_unique_parent_contract(self):
        with microservices() as target:
            java = target / "orders/src/main/java/example"
            java.mkdir()
            (java / "BaseApi.java").write_text(
                'package example;\nimport org.springframework.web.bind.annotation.GetMapping;\ninterface BaseApi { @GetMapping("/items") String items(); }\n'
            )
            (java / "Client.java").write_text(
                'package example;\nimport org.springframework.web.bind.annotation.GetMapping;\n@org.springframework.cloud.openfeign.FeignClient(name="payments")\ninterface Client extends BaseApi, MissingApi { @GetMapping("/direct") String direct(); }\n'
            )
            extraction = await rest_facts(target)
            self.assertFalse(any(op.file.endswith("BaseApi.java") for op in extraction.operations))
            self.assertEqual(
                [
                    op.path
                    for op in extraction.operations
                    if op.file.endswith("example/Client.java")
                ],
                ["/direct"],
            )
            self.assertTrue(any("unresolved" in gap.detail.lower() for gap in extraction.coverage))

    async def test_inherited_varargs_body_keeps_array_type(self):
        with microservices() as target:
            java = target / "orders/src/main/java/example"
            java.mkdir()
            (java / "BaseApi.java").write_text(
                'package example;\nimport org.springframework.web.bind.annotation.PostMapping;\nimport org.springframework.web.bind.annotation.RequestBody;\ninterface BaseApi { @PostMapping("/items") String items(@RequestBody String... values); }\n'
            )
            (java / "Client.java").write_text(
                'package example;\n@org.springframework.cloud.openfeign.FeignClient(name="payments")\ninterface Client extends BaseApi {}\n'
            )
            extraction = await rest_facts(target)
            call = next(op for op in extraction.operations if op.file.endswith("BaseApi.java"))
            self.assertEqual(call.request_type, "java.lang.String[]")
            self.assertTrue(call.request_present)

    async def test_unsubstituted_parameter_signature_withholds_competing_overloads_only(self):
        with microservices() as target:
            java = target / "orders/src/main/java/example"
            java.mkdir()
            (java / "BaseApi.java").write_text(
                'package example;\nimport org.springframework.web.bind.annotation.GetMapping;\ninterface BaseApi<T> {\n  @GetMapping("/generic") String items(T key);\n  @GetMapping("/count") int count();\n}\n'
            )
            (java / "OtherApi.java").write_text(
                'package example;\nimport org.springframework.web.bind.annotation.GetMapping;\ninterface OtherApi { @GetMapping("/specific") String items(String key); }\n'
            )
            (java / "Client.java").write_text(
                'package example;\n@org.springframework.cloud.openfeign.FeignClient(name="payments")\ninterface Client extends BaseApi<String>, OtherApi {}\n'
            )
            extraction = await rest_facts(target)
            calls = [op for op in extraction.operations if "/example/" in op.file]
            self.assertEqual([op.path for op in calls], ["/count"])
            self.assertTrue(any("signature" in gap.detail.lower() for gap in extraction.coverage))

    async def test_conditional_and_custom_registrations_do_not_admit_inherited_contracts(self):
        with microservices() as target:
            java = target / "orders/src/main/java/example"
            java.mkdir()
            (java / "BaseApi.java").write_text(
                'package example;\nimport org.springframework.web.bind.annotation.GetMapping;\ninterface BaseApi { @GetMapping("/items") String items(); }\n'
            )
            child = java / "Client.java"
            for annotation in (
                '@org.springframework.context.annotation.Profile("dev") @org.springframework.cloud.openfeign.FeignClient(name="payments")',
                '@org.springframework.cloud.openfeign.FeignClient(name="payments", configuration=Custom.class)',
            ):
                with self.subTest(annotation=annotation):
                    child.write_text(
                        f"package example;\n{annotation}\ninterface Client extends BaseApi {{}}"
                    )
                    extraction = await rest_facts(target)
                    self.assertFalse(
                        any(op.file.endswith("BaseApi.java") for op in extraction.operations)
                    )
                    self.assertTrue(
                        any("registration" in gap.detail.lower() for gap in extraction.coverage)
                    )

    async def test_framework_mismatch_does_not_reinterpret_parent_annotations(self):
        with microservices() as target:
            java = target / "orders/src/main/java/example"
            java.mkdir()
            (java / "BaseApi.java").write_text(
                'package example;\nimport jakarta.ws.rs.GET;\nimport jakarta.ws.rs.Path;\ninterface BaseApi { @GET @Path("/items") String items(); }\n'
            )
            (java / "Client.java").write_text(
                'package example;\n@org.springframework.cloud.openfeign.FeignClient(name="payments")\ninterface Client extends BaseApi {}\n'
            )
            extraction = await rest_facts(target)
            self.assertFalse(any(op.file.endswith("BaseApi.java") for op in extraction.operations))

    async def test_generated_marker_does_not_hide_owned_api_methods(self):
        with microservices() as target:
            java = target / "orders/src/main/java/example"
            java.mkdir()
            (java / "BaseApi.java").write_text(
                'package example;\nimport org.springframework.web.bind.annotation.GetMapping;\n@javax.annotation.processing.Generated("control")\ninterface BaseApi { @GetMapping("/items") String items(); }\n'
            )
            (java / "Client.java").write_text(
                'package example;\n@org.springframework.cloud.openfeign.FeignClient(name="payments")\ninterface Client extends BaseApi {}\n'
            )
            extraction = await rest_facts(target)
            self.assertEqual(
                len([op for op in extraction.operations if op.file.endswith("BaseApi.java")]), 1
            )

    async def test_foreign_class_routing_and_multiple_verbs_remain_unknown(self):
        with microservices() as target:
            java = target / "orders/src/main/java/example"
            java.mkdir()
            parent = java / "BaseApi.java"
            child = java / "Client.java"
            parent.write_text(
                'package example;\nimport jakarta.ws.rs.GET;\nimport jakarta.ws.rs.Path;\ninterface BaseApi { @GET @Path("/items") String items(); }\n'
            )
            child.write_text(
                'package example;\n@org.eclipse.microprofile.rest.client.inject.RegisterRestClient(baseUri="http://payments")\n@org.springframework.web.bind.annotation.RequestMapping("/wrong")\ninterface Client extends BaseApi {}\n'
            )
            extraction = await rest_facts(target)
            self.assertFalse(any(op.file.endswith("BaseApi.java") for op in extraction.operations))
            parent.write_text(
                'package example;\nimport org.springframework.web.bind.annotation.GetMapping;\nimport org.springframework.web.bind.annotation.PostMapping;\ninterface BaseApi { @GetMapping("/first") @PostMapping("/second") String items(); }\n'
            )
            child.write_text(
                'package example;\n@org.springframework.cloud.openfeign.FeignClient(name="payments")\ninterface Client extends BaseApi {}\n'
            )
            extraction = await rest_facts(target)
            self.assertFalse(any(op.file.endswith("BaseApi.java") for op in extraction.operations))
