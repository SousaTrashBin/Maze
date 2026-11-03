"""Native provider facts distinguish HTTP identity from runtime behavior."""

import json
import tempfile
import unittest
from pathlib import Path

from orchestrator.core.discovery.services import discover_services
from orchestrator.core.java.extraction import extract_java
from orchestrator.core.source import source_identity as fingerprint
from orchestrator.core.tooling.toolchain import run_tool


class ProviderResponseFactTests(unittest.IsolatedAsyncioTestCase):
    async def native_endpoint(self, root):
        """Inspect native JSON before Python qualification or route normalization."""
        before = fingerprint(root)
        facts = json.loads(await run_tool("javaparser", str(root)))
        self.assertEqual(fingerprint(root), before)
        self.assertEqual(list(root.rglob("*.class")), [])
        self.assertEqual(len(facts["endpoints"]), 1)
        return facts["endpoints"][0]

    async def test_private_jakarta_method_abstains_from_operation_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(
                root,
                '@jakarta.ws.rs.GET @jakarta.ws.rs.Path("/items") '
                '@jakarta.ws.rs.Produces("application/json")',
            )
            file = root / "src/main/java/example/Resource.java"
            file.write_text(
                file.read_text()
                .replace(
                    "@org.springframework.web.bind.annotation.RestController",
                    '@jakarta.ws.rs.Path("/")',
                )
                .replace("public String get()", "private String get()")
            )
            endpoint = await self.native_endpoint(root)
            self.assertIsNone(endpoint.get("methods"))
            self.assertIsNone(endpoint.get("response_type"))
            self.assertIsNone(endpoint.get("response_media"))

    async def test_static_provider_method_abstains_from_operation_identity(self):
        for framework in ("spring", "jakarta"):
            with self.subTest(framework=framework), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                annotations = (
                    '@org.springframework.web.bind.annotation.GetMapping(value="/items", produces="application/json")'
                    if framework == "spring"
                    else '@jakarta.ws.rs.GET @jakarta.ws.rs.Path("/items") @jakarta.ws.rs.Produces("application/json")'
                )
                self.subject(root, annotations)
                file = root / "src/main/java/example/Resource.java"
                code = file.read_text().replace("public String get()", "public static String get()")
                if framework == "jakarta":
                    code = code.replace(
                        "@org.springframework.web.bind.annotation.RestController",
                        '@jakarta.ws.rs.Path("/")',
                    )
                file.write_text(code)
                endpoint = await self.native_endpoint(root)
                self.assertIsNone(endpoint.get("methods"))
                self.assertIsNone(endpoint.get("response_type"))
                self.assertIsNone(endpoint.get("response_media"))

    async def test_provider_ancestry_abstains_from_operation_identity(self):
        for ancestry in ("extends Base", "implements Contract"):
            with self.subTest(ancestry=ancestry), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                self.subject(
                    root,
                    '@org.springframework.web.bind.annotation.GetMapping(value="/items", produces="application/json")',
                )
                file = root / "src/main/java/example/Resource.java"
                file.write_text(
                    file.read_text().replace("class Resource {", f"class Resource {ancestry} {{")
                    + '\n@org.springframework.web.bind.annotation.RequestMapping("/inherited/api") '
                    + "class Base {}\n"
                    + '@org.springframework.web.bind.annotation.RequestMapping("/inherited/api") '
                    + "interface Contract {}\n"
                )
                endpoint = await self.native_endpoint(root)
                if ancestry == "implements Contract":
                    self.assertEqual(endpoint.get("methods"), ["GET"])
                    self.assertEqual(endpoint["paths"], ["/inherited/api/items"])
                    self.assertTrue(endpoint["witnesses"])
                else:
                    self.assertIsNone(endpoint.get("methods"))
                self.assertIsNone(endpoint.get("response_type"))
                self.assertIsNone(endpoint.get("response_media"))

    async def test_native_route_preserves_declared_trailing_slash(self):
        for prefix, suffix, expected in (
            ("", "/items/", "/items/"),
            ("/api/", "/items/", "/api/items/"),
            ("/api/", "", "/api/"),
            ("/api", "/", "/api/"),
        ):
            with (
                self.subTest(prefix=prefix, suffix=suffix),
                tempfile.TemporaryDirectory() as directory,
            ):
                root = Path(directory).resolve()
                self.subject(
                    root, f'@org.springframework.web.bind.annotation.GetMapping("{suffix}")'
                )
                file = root / "src/main/java/example/Resource.java"
                file.write_text(
                    file.read_text().replace(
                        "public class Resource",
                        f'@org.springframework.web.bind.annotation.RequestMapping("{prefix}")\npublic class Resource',
                    )
                )
                endpoint = await self.native_endpoint(root)
                self.assertEqual(endpoint["paths"], [expected])
                self.assertEqual(endpoint["methods"], ["GET"])

    async def test_unresolved_route_placeholder_abstains_from_operation_identity(self):
        for prefix, suffix in (("", "/${route}"), ("/${prefix}", "/items")):
            with (
                self.subTest(prefix=prefix, suffix=suffix),
                tempfile.TemporaryDirectory() as directory,
            ):
                root = Path(directory).resolve()
                self.subject(
                    root,
                    f'@org.springframework.web.bind.annotation.GetMapping(value="{suffix}", produces="application/json")',
                )
                file = root / "src/main/java/example/Resource.java"
                file.write_text(
                    file.read_text().replace(
                        "public class Resource",
                        f'@org.springframework.web.bind.annotation.RequestMapping("{prefix}")\npublic class Resource',
                    )
                )
                endpoint = await self.native_endpoint(root)
                self.assertIsNone(endpoint.get("methods"))
                self.assertIsNone(endpoint.get("response_type"))
                self.assertIsNone(endpoint.get("response_media"))
                self.assertEqual(endpoint["paths"], [])
                self.assertTrue(endpoint["uncertain"])

    async def test_qualified_controller_response_body_retains_operation_identity(self):
        for placement in ("method", "class"):
            with self.subTest(placement=placement), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                annotations = '@org.springframework.web.bind.annotation.GetMapping(value="/items", produces="application/json")'
                if placement == "method":
                    annotations += " @org.springframework.web.bind.annotation.ResponseBody"
                self.subject(root, annotations)
                file = root / "src/main/java/example/Resource.java"
                owner = "@org.springframework.stereotype.Controller"
                if placement == "class":
                    owner += "\n@org.springframework.web.bind.annotation.ResponseBody"
                file.write_text(
                    file.read_text().replace(
                        "@org.springframework.web.bind.annotation.RestController", owner
                    )
                )
                endpoint = await self.native_endpoint(root)
                self.assertEqual(endpoint.get("methods"), ["GET"])
                self.assertEqual(endpoint["paths"], ["/items"])
                # This release qualifies declaration identity, not serializer/runtime behavior.
                self.assertIsNone(endpoint.get("response_type"))
                self.assertIsNone(endpoint.get("response_media"))

    async def test_unknown_explicit_method_does_not_inherit_class_method(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(
                root,
                '@org.springframework.web.bind.annotation.RequestMapping(value="/items", method=UNKNOWN, produces="application/json")',
            )
            file = root / "src/main/java/example/Resource.java"
            file.write_text(
                file.read_text().replace(
                    "public class Resource",
                    "@org.springframework.web.bind.annotation.RequestMapping(method=org.springframework.web.bind.annotation.RequestMethod.GET)\npublic class Resource",
                )
            )
            endpoint = (await extract_java(root, discover_services(root))).endpoints[0]
            self.assertIsNone(endpoint.methods)

    async def test_explicit_method_and_media_override_class_declarations(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(
                root,
                '@org.springframework.web.bind.annotation.PostMapping(value="/items", produces="application/json")',
            )
            file = root / "src/main/java/example/Resource.java"
            file.write_text(
                file.read_text().replace(
                    "public class Resource",
                    '@org.springframework.web.bind.annotation.RequestMapping(value="/api", method=org.springframework.web.bind.annotation.RequestMethod.GET, produces="text/plain")\npublic class Resource',
                )
            )
            endpoint = (await extract_java(root, discover_services(root))).endpoints[0]
            self.assertEqual(endpoint.methods, ("POST",))
            self.assertEqual(endpoint.paths, ("/api/items",))
            self.assertEqual(endpoint.response_media, ("application/json",))

    async def test_unknown_serializer_selection_abstains_for_scalar_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(
                root,
                '@org.springframework.web.bind.annotation.GetMapping(value="/items", produces="application/json")',
            )
            (root / "pom.xml").write_text("<project><artifactId>provider</artifactId></project>")
            endpoint = (await extract_java(root, discover_services(root))).endpoints[0]
            self.assertEqual(endpoint.methods, ("GET",))
            self.assertIsNone(endpoint.response_type)

    async def test_jakarta_path_and_method_are_one_declaration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(
                root,
                '@jakarta.ws.rs.GET @jakarta.ws.rs.Path("/items") @jakarta.ws.rs.Produces("application/json")',
            )
            file = root / "src/main/java/example/Resource.java"
            file.write_text(
                file.read_text().replace(
                    "@org.springframework.web.bind.annotation.RestController",
                    '@jakarta.ws.rs.Path("/")',
                )
            )
            endpoint = (await extract_java(root, discover_services(root))).endpoints[0]
            self.assertEqual(endpoint.methods, ("GET",))
            self.assertEqual(endpoint.response_media, ("application/json",))

    async def test_method_identity_is_independent_of_response_qualification(self):
        cases = (
            ('@org.springframework.web.bind.annotation.GetMapping("/items")', "String"),
            (
                '@org.springframework.web.bind.annotation.GetMapping(value="/items", produces="application/json") @org.springframework.web.bind.annotation.ResponseStatus(org.springframework.http.HttpStatus.CREATED)',
                "String",
            ),
            (
                '@org.springframework.web.bind.annotation.RequestMapping(value="/items", method=org.springframework.web.bind.annotation.RequestMethod.GET)',
                "String",
            ),
            (
                '@org.springframework.web.bind.annotation.GetMapping(value="/items", produces="application/json")',
                "org.springframework.http.ResponseEntity<String>",
            ),
        )
        for annotations, response in cases:
            with self.subTest(annotations=annotations), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                self.subject(root, annotations, response)
                facts = await extract_java(root, discover_services(root))
                self.assertEqual(facts.endpoints[0].methods, ("GET",))
                self.assertTrue(
                    facts.endpoints[0].response_media is None
                    or facts.endpoints[0].response_type is None
                )

    async def test_unknown_method_media_never_falls_back_to_class_media(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(
                root,
                '@org.springframework.web.bind.annotation.GetMapping(value="/items", produces=UNKNOWN)',
            )
            file = root / "src/main/java/example/Resource.java"
            file.write_text(
                file.read_text().replace(
                    "public class Resource",
                    '@org.springframework.web.bind.annotation.RequestMapping(produces="application/json")\npublic class Resource',
                )
            )
            endpoint = (await extract_java(root, discover_services(root))).endpoints[0]
            self.assertEqual(endpoint.methods, ("GET",))
            self.assertIsNone(endpoint.response_media)

    async def test_lookalike_annotations_do_not_supply_qualified_methods(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(root, '@example.GetMapping(value="/items", produces="application/json")')
            endpoint = (await extract_java(root, discover_services(root))).endpoints[0]
            self.assertIsNone(endpoint.methods)

    def subject(self, root, annotations, return_type="String"):
        source = root / "src/main/java/example"
        source.mkdir(parents=True)
        (root / "pom.xml").write_text(
            "<project><modelVersion>4.0.0</modelVersion><artifactId>provider</artifactId>"
            "<dependencies><dependency><groupId>org.springframework.boot</groupId>"
            "<artifactId>spring-boot-starter-web</artifactId><version>3.5.6</version>"
            "</dependency></dependencies></project>"
        )
        (source / "Resource.java").write_text(
            "package example;\n"
            "@org.springframework.web.bind.annotation.RestController\n"
            "public class Resource {\n"
            'static { if (System.nanoTime() != 0) throw new AssertionError("target executed"); }\n'
            f"{annotations}\npublic {return_type} get() {{ throw new AssertionError(); }}\n}}\n"
        )

    async def test_methods_and_literal_response_declarations_are_qualified(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(
                root,
                '@org.springframework.web.bind.annotation.GetMapping(value="/items", produces="application/json")',
            )
            before = fingerprint(root)
            facts = await extract_java(root, discover_services(root))
            endpoint = facts.endpoints[0]
            self.assertEqual(endpoint.methods, ("GET",))
            self.assertEqual(endpoint.response_type, "java.lang.String")
            self.assertEqual(endpoint.response_media, ("application/json",))
            self.assertEqual(fingerprint(root), before)
            self.assertEqual(list(root.rglob("*.class")), [])
