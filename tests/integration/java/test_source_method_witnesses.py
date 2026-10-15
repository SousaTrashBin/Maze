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
        }
        for key, value in (("line", True), ("line", 0), ("parameter_count", -1)):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                JavaSourceMethod.parse({**row, key: value})
