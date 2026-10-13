"""Keep feature ownership, entrypoints and runtime evaluation separate."""

import ast
import importlib.util
import unittest

import networkx as nx

from tests.support.paths import PROJECT_ROOT


def imported_modules(tree: ast.AST, package: str, modules: set[str]) -> set[str]:
    imports = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            name = node.module or ""
            if node.level:
                name = importlib.util.resolve_name("." * node.level + name, package)
            children = {name + "." + alias.name for alias in node.names}
            imports.update(children & modules or {name})
    return imports


def eager_tree(tree: ast.AST) -> ast.AST:
    class EagerImports(ast.NodeTransformer):
        def visit_FunctionDef(self, node):
            return None

        def visit_AsyncFunctionDef(self, node):
            return None

        def visit_If(self, node):
            if isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING":
                return [self.visit(child) for child in node.orelse]
            return self.generic_visit(node)

    return EagerImports().visit(tree)


class ArchitectureBoundaryTests(unittest.TestCase):
    def test_core_codecs_comparators_and_evaluation_keep_their_boundaries(self):
        root = PROJECT_ROOT / "orchestrator"
        paths = {
            ".".join(p.relative_to(PROJECT_ROOT).with_suffix("").parts).removesuffix(".__init__"): p
            for p in root.rglob("*.py")
        }
        for module, path in paths.items():
            relative = path.relative_to(root)
            package = module if path.name == "__init__.py" else module.rpartition(".")[0]
            for imported in imported_modules(ast.parse(path.read_text()), package, set(paths)):
                with self.subTest(module=module, imported=imported):
                    self.assertFalse(imported == "tests" or imported.startswith("tests."))
                    if not imported.startswith("orchestrator."):
                        continue
                    layer = relative.parts[0]
                    if layer == "core":
                        self.assertTrue(imported.startswith("orchestrator.core."))
                    if layer == "logical_analysis":
                        self.assertTrue(
                            imported.startswith(
                                ("orchestrator.core.", "orchestrator.logical_analysis.")
                            )
                        )
                    if layer == "reporting":
                        self.assertTrue(
                            imported.startswith(("orchestrator.core.", "orchestrator.reporting."))
                        )
                    if layer == "pipeline" and path.name not in {"cli.py", "__main__.py"}:
                        self.assertFalse(imported.startswith("orchestrator.cli."))
                    if relative.parts[:2] == ("evaluation", "static"):
                        self.assertFalse(
                            imported.startswith(
                                (
                                    "orchestrator.cli.",
                                    "orchestrator.evaluation.runtime",
                                    "orchestrator.evaluation.cli",
                                )
                            )
                        )
                    if path.name != "__main__.py":
                        self.assertNotIn("__main__", imported.split("."))
                    if relative.as_posix() == "pipeline/artifacts/codecs.py":
                        self.assertNotEqual(
                            imported, "orchestrator.pipeline.preparation.coordinator"
                        )
                    if path.stem in {
                        "dto_compatibility",
                        "wire_compatibility",
                        "request_compatibility",
                    }:
                        self.assertNotEqual(
                            imported, "orchestrator.logical_analysis.contracts.rest_compatibility"
                        )
                    if layer == "core" and relative.parts[1] != "analysis":
                        self.assertNotIn(
                            imported,
                            {
                                "orchestrator.core.analysis.context",
                                "orchestrator.core.analysis.runner",
                                "orchestrator.core.analysis.context_validator",
                            },
                        )

    def test_relative_and_lazy_imports_are_resolved(self):
        tree = ast.parse(
            "import orchestrator.reporting.terminal\nfrom .. import results\nasync def lazy():\n    from . import models\n"
        )
        modules = {"orchestrator.core.results", "orchestrator.core.java.models"}
        self.assertEqual(
            imported_modules(tree, "orchestrator.core.java", modules),
            {
                "orchestrator.reporting.terminal",
                "orchestrator.core.results",
                "orchestrator.core.java.models",
            },
        )
        self.assertEqual(
            imported_modules(eager_tree(tree), "orchestrator.core.java", modules),
            {"orchestrator.reporting.terminal", "orchestrator.core.results"},
        )

    def test_test_helpers_do_not_import_test_suites(self):
        for folder in ("unit", "integration", "e2e", "support"):
            for path in (PROJECT_ROOT / "tests" / folder).rglob("*.py"):
                module = ".".join(
                    path.relative_to(PROJECT_ROOT).with_suffix("").parts
                ).removesuffix(".__init__")
                package = module if path.name == "__init__.py" else module.rpartition(".")[0]
                for imported in imported_modules(ast.parse(path.read_text()), package, set()):
                    with self.subTest(path=path, imported=imported):
                        self.assertFalse(
                            imported.startswith(("tests.unit", "tests.integration", "tests.e2e"))
                        )

    def test_no_eager_import_cycles(self):
        paths = {
            ".".join(p.relative_to(PROJECT_ROOT).with_suffix("").parts).removesuffix(".__init__"): p
            for p in (PROJECT_ROOT / "orchestrator").rglob("*.py")
        }
        graph = nx.DiGraph()
        graph.add_nodes_from(paths)
        for module, path in paths.items():
            package = module if path.name == "__init__.py" else module.rpartition(".")[0]
            imports = imported_modules(eager_tree(ast.parse(path.read_text())), package, set(paths))
            graph.add_edges_from((module, imported) for imported in imports & paths.keys())
        self.assertEqual(list(nx.simple_cycles(graph)), [])

    def test_package_initializers_only_document_ownership(self):
        for path in (PROJECT_ROOT / "orchestrator").rglob("__init__.py"):
            with self.subTest(path=path):
                self.assertTrue(
                    all(
                        isinstance(n, ast.Expr)
                        and isinstance(n.value, ast.Constant)
                        and isinstance(n.value.value, str)
                        for n in ast.parse(path.read_text()).body
                    )
                )
