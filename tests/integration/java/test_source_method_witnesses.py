"""Qualified method witnesses preserve overloads and unresolved parameter types."""

import tempfile
import unittest
from pathlib import Path

from orchestrator.core.discovery.services import discover_services
from orchestrator.core.java.extraction import extract_java
from orchestrator.core.java.models import JavaSourceMethod


class SourceMethodWitnessTests(unittest.IsolatedAsyncioTestCase):
    async def test_overloads_annotations_and_varargs_preserve_method_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "pom.xml").write_text(
                "<project><modelVersion>4.0.0</modelVersion><groupId>example</groupId>"
                "<artifactId>service</artifactId><version>1</version></project>"
            )
            source = root / "src/main/java/example/Resource.java"
            source.parent.mkdir(parents=True)
            source.write_text(
                "package example;\nclass Resource {\n"
                "  @Deprecated\n  public String get(String value) { return value; }\n"
                "  public String get(int value) { return null; }\n"
                "  public void push(String... values) {}\n"
                "  public void unresolved(Missing value) {}\n}\n"
            )
            facts = await extract_java(root, discover_services(root))
            methods = {method.signature: method for method in facts.source_methods}
            self.assertEqual(
                set(methods),
                {"get(java.lang.String)", "get(int)", "push(java.lang.String[])", None},
            )
            method = methods["get(java.lang.String)"]
            self.assertEqual(method.file, "src/main/java/example/Resource.java")
            self.assertEqual(method.declaring_type, "example.Resource")
            self.assertEqual((method.name, method.line, method.parameter_count), ("get", 3, 1))
            self.assertEqual(methods[None].name, "unresolved")
            self.assertEqual(list(root.rglob("*.class")), [])

    def test_invalid_source_locations_and_arities_are_rejected(self):
        row = {
            "file": "Resource.java",
            "line": 1,
            "declaring_type": "example.Resource",
            "name": "get",
            "parameter_count": 0,
            "signature": "get()",
            "end_line": 2,
            "calls": ["example.Resource#get/0", "example.Resource#get/0"],
            "supertypes": [],
            "loop_calls": ["example.Resource#get/0"],
            "statements": 3,
        }
        self.assertEqual(JavaSourceMethod.parse(row).key, "example.Resource#get/0")
        for key, value in (
            ("line", True),
            ("line", 0),
            ("parameter_count", -1),
            ("end_line", 0),
            ("calls", [""]),
            ("supertypes", "x"),
            ("loop_calls", ["example.Other#get/0"]),
            ("statements", -1),
        ):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                JavaSourceMethod.parse({**row, key: value})

    async def test_method_ranges_resolved_callees_and_interface_ancestors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "pom.xml").write_text(
                "<project><modelVersion>4.0.0</modelVersion><groupId>example</groupId>"
                "<artifactId>service</artifactId><version>1</version></project>"
            )
            base = root / "src/main/java/example"
            base.mkdir(parents=True)
            (base / "Api.java").write_text(
                "package example;\ninterface Api { String find(String id); }\n"
            )
            (base / "Impl.java").write_text(
                "package example;\nclass Impl implements Api {\n"
                "  public String find(String id) {\n    return helper(id).trim();\n  }\n"
                "  private String helper(String id) { return id; }\n}\n"
            )
            (base / "Controller.java").write_text(
                "package example;\nclass Controller {\n  private Api api;\n"
                "  String get(String id) { return api.find(id); }\n}\n"
            )
            facts = await extract_java(root, discover_services(root))
            methods = {method.key: method for method in facts.source_methods}
            find = methods["example.Impl#find/1"]
            self.assertEqual((find.line, find.end_line), (3, 5))
            self.assertEqual(find.calls, ("example.Impl#helper/1",))
            self.assertIn("example.Api", find.supertypes)
            self.assertEqual(methods["example.Controller#get/1"].calls, ("example.Api#find/1",))

    async def test_call_sites_statements_and_data_access_receivers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "pom.xml").write_text(
                "<project><modelVersion>4.0.0</modelVersion><groupId>example</groupId>"
                "<artifactId>service</artifactId><version>1</version></project>"
            )
            base = root / "src/main/java/example"
            base.mkdir(parents=True)
            (base / "ItemRepository.java").write_text(
                "package example;\nimport org.springframework.data.jpa.repository.JpaRepository;\n"
                "interface ItemRepository extends JpaRepository<Item, Long> {}\n"
            )
            (base / "Item.java").write_text(
                "package example;\nimport io.quarkus.hibernate.orm.panache.PanacheEntity;\n"
                "class Item extends PanacheEntity { String name; }\n"
            )
            (base / "Service.java").write_text(
                "package example;\nimport org.springframework.jdbc.core.JdbcTemplate;\n"
                "class Service {\n"
                "  private ItemRepository repository;\n  private JdbcTemplate jdbc;\n"
                "  int helper() { return 1; }\n"
                "  int run(java.util.List<String> ids) {\n"
                "    helper();\n    helper();\n"
                "    for (String id : ids) { helper(); }\n"
                "    repository.findAll();\n"
                '    jdbc.queryForList("select 1");\n'
                "    java.util.function.LongSupplier counter = () -> Item.count();\n"
                "    Item item = new Item();\n    item.persist();\n    item.toString();\n"
                "    return 0;\n  }\n}\n"
            )
            facts = await extract_java(root, discover_services(root))
            run = next(m for m in facts.source_methods if m.name == "run")
            self.assertEqual(run.calls, ("example.Service#helper/0",) * 3)
            self.assertEqual(run.loop_calls, ("example.Service#helper/0",))
            # Every non-block statement, including the loop body call and the lambda body.
            self.assertEqual(run.statements, 12)
            self.assertEqual(
                sorted((a.line, a.kind, a.receiver) for a in facts.data_access),
                [
                    (11, "repository", "example.ItemRepository"),
                    (12, "jdbc", "org.springframework.jdbc.core.JdbcTemplate"),
                    (13, "panache", "example.Item"),
                    (15, "panache", "example.Item"),
                ],
            )
            self.assertEqual(
                {a.file for a in facts.data_access}, {"src/main/java/example/Service.java"}
            )
