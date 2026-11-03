"""Spring Data REST operation inventory comes from Java ASTs and owned ancestry."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from orchestrator.core.source import source_identity as fingerprint
from orchestrator.core.tooling.toolchain import tool_command


class SpringDataRestFactTests(unittest.TestCase):
    def write(self, root: Path, name: str, code: str) -> None:
        source = root / "src/main/java/example" / name
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("package example;\n" + code)

    def subject(self, root: Path, body: str = "", parent: str = "CrudRepository<Person, Long>"):
        self.write(root, "Person.java", "public record Person(Long id, String name) {}\n")
        self.write(
            root,
            "People.java",
            "import org.springframework.data.repository.CrudRepository;\n"
            "import org.springframework.data.rest.core.annotation.RepositoryRestResource;\n"
            "import org.springframework.data.rest.core.annotation.RestResource;\n"
            '@RepositoryRestResource(path="people")\n'
            f"public interface People extends {parent} {{\n{body}\n}}\n",
        )

    def facts(self, root: Path) -> dict:
        before = fingerprint(root)
        result = subprocess.run(
            (*tool_command("javaparser"), str(root)),
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        self.assertEqual(fingerprint(root), before)
        self.assertEqual(list(root.rglob("*.class")), [])
        return json.loads(result.stdout)

    def operations(self, facts: dict) -> dict[str, set[str]]:
        return {
            path: set(endpoint["methods"])
            for endpoint in facts["endpoints"]
            if endpoint.get("origin") == "framework_convention"
            for path in endpoint["paths"]
        }

    def test_crud_and_declared_search_are_hal_source_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(
                root,
                '@RestResource(path="names") java.util.List<Person> findByName(String name);',
            )
            facts = self.facts(root)
            self.assertEqual(
                self.operations(facts),
                {
                    "/people": {"GET", "HEAD", "POST"},
                    "/people/{id}": {"GET", "HEAD", "PUT", "PATCH", "DELETE"},
                    "/people/search": {"GET", "HEAD"},
                    "/people/search/names": {"GET", "HEAD"},
                },
            )
            for endpoint in facts["endpoints"]:
                self.assertIsNone(endpoint["response_type"])
                self.assertEqual(endpoint["response_media"], ["application/hal+json"])
                self.assertFalse(endpoint["uncertain"])
                self.assertEqual(endpoint["conditions"], [])
                self.assertTrue(endpoint["witnesses"])
            self.assertEqual(facts["http_calls"], [])

    def test_disabled_repository_and_methods_are_not_exposed(self):
        for annotation in ("RepositoryRestResource", "RestResource"):
            with self.subTest(annotation=annotation), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                self.subject(root)
                path = root / "src/main/java/example/People.java"
                path.write_text(
                    path.read_text().replace(
                        '@RepositoryRestResource(path="people")', f"@{annotation}(exported=false)"
                    )
                )
                self.assertEqual(self.operations(self.facts(root)), {})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(root)
            path = root / "src/main/java/example/People.java"
            path.write_text(
                path.read_text().replace(
                    '@RepositoryRestResource(path="people")',
                    "@org.springframework.data.repository.NoRepositoryBean",
                )
            )
            self.assertEqual(self.operations(self.facts(root)), {})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(
                root,
                "@RestResource(exported=false) Person save(Person value);\n"
                "@RestResource(exported=false) void deleteById(Long id);\n"
                "@RestResource(exported=false) void delete(Person value);\n"
                "@RestResource(exported=false) java.util.List<Person> findByName(String value);",
            )
            self.assertEqual(
                self.operations(self.facts(root)),
                {"/people": {"GET", "HEAD"}, "/people/{id}": {"GET", "HEAD"}},
            )

    def test_partial_delete_suppression_reports_the_unknown_overload(self):
        for body, uncertain in (
            ("@RestResource(exported=false) void deleteById(Long id);", True),
            (
                "@RestResource(exported=false) void deleteById(Long id); "
                "@RestResource(exported=false) void delete(Person value);",
                False,
            ),
        ):
            with self.subTest(body=body), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                self.subject(root, body)
                facts = self.facts(root)
                self.assertNotIn("DELETE", self.operations(facts)["/people/{id}"])
                gaps = [row for row in facts["coverage"] if "delete overload" in row["detail"]]
                self.assertEqual(bool(gaps), uncertain)
                if uncertain:
                    self.assertEqual(gaps[0]["file"], "src/main/java/example/People.java")
                    self.assertEqual(gaps[0]["line"], 7)

    def test_query_method_conditions_do_not_guard_other_routes(self):
        for annotation, kind in (
            ('@org.springframework.context.annotation.Profile("prod")', "profile"),
            (
                '@org.springframework.boot.autoconfigure.condition.ConditionalOnProperty(name="api.enabled")',
                "custom",
            ),
        ):
            with self.subTest(annotation=annotation), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                self.subject(
                    root,
                    annotation + " java.util.List<Person> findByName(String value); "
                    "java.util.List<Person> findByLastName(String value);",
                )
                facts = self.facts(root)
                for endpoint in facts["endpoints"]:
                    guarded = endpoint["paths"] == ["/people/search/findByName"]
                    self.assertEqual(endpoint["uncertain"], guarded)
                    self.assertEqual(bool(endpoint["conditions"]), guarded)
                    if guarded:
                        self.assertEqual(endpoint["conditions"][0]["kind"], kind)

    def test_owned_generic_parent_supplies_methods_and_witnesses(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(root, parent="Base<Person, Long>")
            self.write(
                root,
                "Base.java",
                "import org.springframework.data.repository.CrudRepository;\n"
                "import org.springframework.data.repository.NoRepositoryBean;\n"
                "import org.springframework.data.rest.core.annotation.RestResource;\n"
                "@NoRepositoryBean interface Base<D, I> extends CrudRepository<D, I> {\n"
                '@RestResource(path="names") java.util.List<D> findByName(String value);\n'
                "@RestResource(exported=false) <S extends D> S save(S value);\n}",
            )
            facts = self.facts(root)
            self.assertEqual(self.operations(facts)["/people"], {"GET", "HEAD"})
            self.assertEqual(self.operations(facts)["/people/{id}"], {"GET", "HEAD", "DELETE"})
            search = next(e for e in facts["endpoints"] if e["paths"] == ["/people/search/names"])
            self.assertEqual(
                {w["file"] for w in search["witnesses"]},
                {"src/main/java/example/People.java", "src/main/java/example/Base.java"},
            )
            self.assertFalse(any("Base" in p for p in self.operations(facts)))

    def test_repository_and_paging_do_not_invent_crud_operations(self):
        for parent, expected in (
            ("org.springframework.data.repository.Repository<Person, Long>", {}),
            (
                "org.springframework.data.repository.PagingAndSortingRepository<Person, Long>",
                {"/people": {"GET", "HEAD"}},
            ),
        ):
            with self.subTest(parent=parent), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                self.subject(root, parent=parent)
                facts = self.facts(root)
                self.assertEqual(self.operations(facts), expected)
                if not expected:
                    self.assertTrue(
                        any("no supported" in row["detail"] for row in facts["coverage"])
                    )

    def test_lookalikes_and_unresolved_or_competing_generics_abstain(self):
        cases = (
            ("CrudRepository", "fake.CrudRepository", "lookalike parent"),
            ("RepositoryRestResource", "fake.RepositoryRestResource", "lookalike annotation"),
            ("Person, Long", "Missing, Long", "missing domain"),
            ("Person, Long", "Person, Missing", "missing ID"),
            ("Person, Long", "Person, ?", "wildcard ID"),
            (
                "CrudRepository<Person, Long>",
                "CrudRepository<Person, Long>, org.springframework.data.repository.Repository<Person, String>",
                "competing domain/ID",
            ),
        )
        for old, new, label in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                self.subject(root)
                path = root / "src/main/java/example/People.java"
                text = path.read_text()
                if old in {"CrudRepository", "RepositoryRestResource"}:
                    prefix = (
                        "org.springframework.data.repository."
                        if old == "CrudRepository"
                        else "org.springframework.data.rest.core.annotation."
                    )
                    text = text.replace(prefix + old, new)
                else:
                    text = text.replace(old, new)
                path.write_text(text)
                facts = self.facts(root)
                self.assertEqual(self.operations(facts), {})
                # A lookalike annotation does not establish Spring Data REST ownership.
                if label != "lookalike annotation":
                    self.assertTrue(facts["coverage"])

    def test_custom_exposure_and_nonliteral_paths_abstain(self):
        for kind in ("java", "properties", "yaml", "path", "exported", "lookalike_query"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                self.subject(root)
                if kind == "java":
                    self.write(
                        root,
                        "Config.java",
                        "class Config implements org.springframework.data.rest.webmvc.config.RepositoryRestConfigurer {}",
                    )
                elif kind in {"properties", "yaml"}:
                    resource = root / "src/main/resources" / f"application.{kind}"
                    resource.parent.mkdir(parents=True)
                    resource.write_text(
                        "spring.data.rest.base-path=/api"
                        if kind == "properties"
                        else "spring:\n  data:\n    rest:\n      base-path: /api\n"
                    )
                elif kind == "lookalike_query":
                    self.subject(
                        root,
                        '@org.springframework.data.custom.Query("x") java.util.List<Person> custom();',
                    )
                else:
                    path = root / "src/main/java/example/People.java"
                    path.write_text(
                        path.read_text().replace(
                            'path="people"',
                            "path=PATH" if kind == "path" else 'path="people", exported=FLAG',
                        )
                    )
                facts = self.facts(root)
                self.assertEqual(self.operations(facts), {})
                self.assertTrue(
                    any("Spring Data REST" in row["detail"] for row in facts["coverage"])
                )

    def test_profile_and_conditional_declarations_record_guards(self):
        for annotation, kind in (
            ('@org.springframework.context.annotation.Profile("prod")', "profile"),
            (
                '@org.springframework.boot.autoconfigure.condition.ConditionalOnProperty(name="api.enabled")',
                "custom",
            ),
        ):
            with self.subTest(annotation=annotation), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                self.subject(root)
                path = root / "src/main/java/example/People.java"
                path.write_text(
                    path.read_text().replace("public interface", annotation + "\npublic interface")
                )
                facts = self.facts(root)
                self.assertTrue(self.operations(facts))
                for endpoint in facts["endpoints"]:
                    self.assertTrue(endpoint["uncertain"])
                    self.assertEqual(endpoint["conditions"][0]["kind"], kind)
                    self.assertEqual(
                        endpoint["conditions"][0]["expression"].replace(" ", ""), annotation
                    )

    def test_query_overload_or_path_collision_does_not_leave_partial_inventory(self):
        for body in (
            "java.util.List<Person> findByName(String value); java.util.List<Person> findByName(Long value);",
            '@RestResource(path="same") java.util.List<Person> findByName(String value); @RestResource(path="same") java.util.List<Person> findByIdNumber(Long value);',
        ):
            with self.subTest(body=body), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                self.subject(root, body)
                facts = self.facts(root)
                self.assertEqual(self.operations(facts), {})
                self.assertTrue(facts["coverage"])

    def test_competing_source_parent_methods_abstain(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(root, parent="Left<Person, Long>, Right<Person, Long>")
            for owner in ("Left", "Right"):
                self.write(
                    root,
                    f"{owner}.java",
                    f"interface {owner}<D, I> extends org.springframework.data.repository.CrudRepository<D, I> {{"
                    f'@org.springframework.data.rest.core.annotation.RestResource(path="{owner.lower()}") '
                    "java.util.List<D> findByName(String value);}",
                )
            facts = self.facts(root)
            self.assertEqual(self.operations(facts), {})
            self.assertTrue(
                any("ambiguous inherited" in row["detail"] for row in facts["coverage"])
            )

    def test_default_inflected_path_is_covered_as_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            self.subject(root)
            path = root / "src/main/java/example/People.java"
            path.write_text(
                path.read_text().replace(
                    '@RepositoryRestResource(path="people")', "@RepositoryRestResource"
                )
            )
            facts = self.facts(root)
            self.assertEqual(self.operations(facts), {})
            self.assertTrue(any("pluralized" in row["detail"] for row in facts["coverage"]))
