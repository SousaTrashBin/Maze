"""Owned provider mappings remain declarations with concrete implementation witnesses."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


class InheritedProviderInterfaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.compilation = tempfile.TemporaryDirectory(prefix="maze-provider-parser-")
        cls.addClassCleanup(cls.compilation.cleanup)
        installation = json.loads((ROOT / ".tools/installation.json").read_text())
        cls.java = Path(installation["java"])
        jars = json.loads((ROOT / "toolchain.lock.json").read_text())["javaparser"]["jars"]
        libraries = [str(ROOT / ".tools/lib" / entry["name"]) for entry in jars]
        classes = Path(cls.compilation.name) / "classes"
        classes.mkdir()
        subprocess.run(
            [
                str(cls.java.with_name("javac")),
                "--release",
                "17",
                "-proc:none",
                "-Xlint:unchecked,deprecation",
                "-Werror",
                "-cp",
                os.pathsep.join(libraries),
                "-d",
                str(classes),
                str(ROOT / "tools/java/MazeJavaFacts.java"),
                *map(str, sorted((ROOT / "tools/java/src/main/java/maze/facts").glob("*.java"))),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        cls.classpath = os.pathsep.join((str(classes), *libraries))

    def facts(self, sources, excluded=()):
        with tempfile.TemporaryDirectory(prefix="maze-provider-source-") as temporary:
            target = Path(temporary).resolve()
            source = target / "src/main/java/example"
            source.mkdir(parents=True)
            for name, code in sources.items():
                (source / name).write_text("package example;\n" + code)
            inputs = target / "inputs.json"
            inputs.write_text(
                json.dumps(
                    {
                        "source_roots": [str(target / "src/main/java")],
                        "sources": [str(source / name) for name in sources if name not in excluded],
                        "dependencies": [],
                    }
                )
            )
            result = subprocess.run(
                [str(self.java), "-cp", self.classpath, "MazeJavaFacts", str(target), str(inputs)],
                check=True,
                capture_output=True,
                text=True,
            )
            return json.loads(result.stdout)

    def test_jax_mapping_retains_owned_interface_and_concrete_implementation_witnesses(self):
        facts = self.facts(
            {
                "HeroesResource.java": """
@jakarta.ws.rs.Path("/heroes")
interface HeroesResource {
 @jakarta.ws.rs.GET @jakarta.ws.rs.Path("/{id}")
 @org.eclipse.microprofile.openapi.annotations.Operation(summary="documented")
 String get(long id);
}
""",
                "HeroResource.java": """
@jakarta.enterprise.context.ApplicationScoped
class HeroResource implements HeroesResource {
 @Override public String get(long id) { return "unproven wire response"; }
}
""",
            }
        )
        self.assertEqual(len(facts["endpoints"]), 1, facts)
        endpoint = facts["endpoints"][0]
        self.assertEqual(endpoint["file"], "src/main/java/example/HeroResource.java")
        self.assertEqual(endpoint["line"], 5)
        self.assertEqual(endpoint["paths"], ["/heroes/{id}"])
        self.assertEqual(endpoint["methods"], ["GET"])
        self.assertIsNone(endpoint["response_type"])
        self.assertIsNone(endpoint["response_media"])
        self.assertEqual(endpoint["origin"], "direct_source")
        self.assertTrue(endpoint["uncertain"])
        self.assertTrue(endpoint["conditions"])
        self.assertEqual(
            {witness["file"] for witness in endpoint["witnesses"]},
            {
                "src/main/java/example/HeroResource.java",
                "src/main/java/example/HeroesResource.java",
            },
        )
        self.assertFalse(facts["payloads"])

    def test_spring_class_prefix_and_own_mapping_override_interface_declarations(self):
        facts = self.facts(
            {
                "Api.java": """
@org.springframework.web.bind.annotation.RequestMapping("/interface")
interface Api {
 @org.springframework.web.bind.annotation.GetMapping("/items") String items();
 @org.springframework.web.bind.annotation.GetMapping("/old") String own();
}
""",
                "Resource.java": """
@org.springframework.web.bind.annotation.RestController
@org.springframework.web.bind.annotation.RequestMapping("/concrete")
class Resource implements Api {
 @Override public String items() { return "items"; }
 @Override @org.springframework.web.bind.annotation.PostMapping("/own")
 public String own() { return "own"; }
}
""",
            }
        )
        self.assertEqual(
            {(tuple(row["paths"]), tuple(row["methods"])) for row in facts["endpoints"]},
            {(("/concrete/items",), ("GET",)), (("/concrete/own",), ("POST",))},
        )
        self.assertTrue(all(row["response_type"] is None for row in facts["endpoints"]))

    def test_jax_method_annotation_suppresses_inheritance_and_direct_routes_still_work(self):
        facts = self.facts(
            {
                "Api.java": """
interface Api {
 @jakarta.ws.rs.GET @jakarta.ws.rs.Path("/inherited") String hidden();
 @jakarta.ws.rs.GET @jakarta.ws.rs.Path("/old") String own();
}
""",
                "Resource.java": """
@jakarta.ws.rs.Path("/concrete")
class Resource implements Api {
 @jakarta.ws.rs.Produces("application/json") public String hidden() { return "hidden"; }
 @jakarta.ws.rs.POST @jakarta.ws.rs.Path("/own") public String own() { return "own"; }
}
@jakarta.ws.rs.Path("/direct")
class Direct { @jakarta.ws.rs.GET public String get() { return "direct"; } }
""",
            }
        )
        self.assertEqual(
            {(tuple(row["paths"]), tuple(row["methods"])) for row in facts["endpoints"]},
            {(("/concrete/own",), ("POST",)), (("/direct",), ("GET",))},
        )
        self.assertTrue(any("suppress inherited" in row["detail"] for row in facts["coverage"]))

    def test_ambiguous_default_custom_client_and_foreign_interfaces_abstain(self):
        for interface, extra, excluded in (
            (
                '@jakarta.ws.rs.Path("/api") interface Api { @jakarta.ws.rs.GET String get(); }',
                "interface Other { @jakarta.ws.rs.POST String get(); }",
                (),
            ),
            (
                'interface Api { @jakarta.ws.rs.GET default String get() { return "default"; } }',
                "",
                (),
            ),
            ("@example.Custom interface Api { @jakarta.ws.rs.GET String get(); }", "", ()),
            (
                "@org.eclipse.microprofile.rest.client.inject.RegisterRestClient interface Api { @jakarta.ws.rs.GET String get(); }",
                "",
                (),
            ),
            ("interface Api { @jakarta.ws.rs.GET String get(); }", "", ("Api.java",)),
            ("interface Api extends Foreign { @jakarta.ws.rs.GET String get(); }", "", ()),
            ("interface Api { @example.GET String get(); }", "", ()),
        ):
            with self.subTest(interface=interface, extra=extra, excluded=excluded):
                facts = self.facts(
                    {
                        "Api.java": interface + "\n" + extra,
                        "Resource.java": '@jakarta.ws.rs.Path("/resource") class Resource implements Api'
                        + (", Other" if extra else "")
                        + ' { public String get() { return "get"; } }',
                    },
                    excluded,
                )
                self.assertFalse(facts["endpoints"], facts)
                self.assertTrue(facts["coverage"], facts)

    def test_unique_overload_signatures_do_not_pick_an_arbitrary_interface_method(self):
        facts = self.facts(
            {
                "Api.java": """
interface Api {
 @jakarta.ws.rs.GET @jakarta.ws.rs.Path("/number") String get(long id);
 @jakarta.ws.rs.GET @jakarta.ws.rs.Path("/text") String get(String id);
}
""",
                "Resource.java": """
@jakarta.ws.rs.Path("/resource") class Resource implements Api {
 public String get(long id) { return "number"; }
 public String get(String id) { return "text"; }
}
""",
            }
        )
        self.assertEqual(
            {tuple(row["paths"]) for row in facts["endpoints"]},
            {("/resource/number",), ("/resource/text",)},
        )

    def test_unrelated_owned_and_foreign_interfaces_do_not_invent_provider_gaps(self):
        facts = self.facts(
            {
                "Domain.java": "interface Domain { String name(); }",
                "Ordinary.java": """
class Ordinary implements Domain, java.io.Serializable, Runnable {
 public String name() { return "ordinary"; }
 public void run() {}
}
class Unresolved implements ForeignDomain {
 public String value() { return "unresolved domain"; }
}
""",
            }
        )
        self.assertFalse(facts["endpoints"])
        self.assertFalse(any("Inherited provider:" in row["detail"] for row in facts["coverage"]))

    def test_concrete_method_mapping_keeps_the_unique_interface_prefix(self):
        for spring in (False, True):
            with self.subTest(spring=spring):
                prefix = (
                    "org.springframework.web.bind.annotation.RequestMapping"
                    if spring
                    else "jakarta.ws.rs.Path"
                )
                get = (
                    '@org.springframework.web.bind.annotation.GetMapping("/old")'
                    if spring
                    else '@jakarta.ws.rs.GET @jakarta.ws.rs.Path("/old")'
                )
                post = (
                    '@org.springframework.web.bind.annotation.PostMapping("/own")'
                    if spring
                    else '@jakarta.ws.rs.POST @jakarta.ws.rs.Path("/own")'
                )
                registration = (
                    "org.springframework.web.bind.annotation.RestController"
                    if spring
                    else "jakarta.enterprise.context.ApplicationScoped"
                )
                facts = self.facts(
                    {
                        "Api.java": f'@{prefix}("/interface") interface Api {{ {get} String get(); }}',
                        "Resource.java": f'@{registration} class Resource implements Api {{ {post} public String get() {{ return "own"; }} }}',
                    }
                )
                self.assertEqual(len(facts["endpoints"]), 1, facts)
                endpoint = facts["endpoints"][0]
                self.assertEqual(endpoint["paths"], ["/interface/own"])
                self.assertEqual(endpoint["methods"], ["POST"])
                self.assertEqual(bool(endpoint["conditions"]), not spring)
                self.assertIsNone(endpoint["response_type"])
                self.assertTrue(any("Api.java" in row["file"] for row in endpoint["witnesses"]))

    def test_competing_interface_roots_do_not_choose_per_method_provider_registration(self):
        facts = self.facts(
            {
                "Api.java": '@jakarta.ws.rs.Path("/one") interface Api { @jakarta.ws.rs.GET String get(); }',
                "Other.java": '@jakarta.ws.rs.Path("/two") interface Other { @jakarta.ws.rs.POST String post(); }',
                "Resource.java": """
@jakarta.enterprise.context.ApplicationScoped class Resource implements Api, Other {
 public String get() { return "get"; }
 public String post() { return "post"; }
}
""",
            }
        )
        self.assertFalse(facts["endpoints"], facts)
        self.assertTrue(any("Inherited provider:" in row["detail"] for row in facts["coverage"]))

    def test_inherited_routes_keep_terminal_slashes_and_html_controllers_stay_excluded(self):
        facts = self.facts(
            {
                "Api.java": "interface Api { @org.springframework.web.bind.annotation.GetMapping String get(); }",
                "Resource.java": """
@org.springframework.web.bind.annotation.RestController
@org.springframework.web.bind.annotation.RequestMapping("/api/")
class Resource implements Api { public String get() { return "api"; } }
@org.springframework.stereotype.Controller
class Html implements Api {
 @org.springframework.web.bind.annotation.GetMapping("/html") public String get() { return "view"; }
}
""",
            }
        )
        self.assertEqual(len(facts["endpoints"]), 1, facts)
        self.assertEqual(facts["endpoints"][0]["paths"], ["/api/"])

    def test_mapping_checks_do_not_mutate_later_owned_compilation_units(self):
        facts = self.facts(
            {
                "Resource.java": """
@jakarta.enterprise.context.ApplicationScoped class Resource implements Api {
 @Override public String get() { return "resource"; }
}
""",
                "Api.java": '@jakarta.ws.rs.Path("/api") interface Api { @jakarta.ws.rs.GET String get(); }',
            }
        )
        self.assertEqual(len(facts["endpoints"]), 1, facts)
        self.assertEqual(len(facts["source_methods"]), 2)
        self.assertEqual(len(facts["responses"]), 2)
