"""Bounded urllib AST evidence, without importing or executing target modules."""

import ast
from collections.abc import Iterator, Mapping
from pathlib import PurePosixPath

from orchestrator.core.coverage import CoverageIssue, CoverageReason
from orchestrator.core.discovery.configuration_destinations import (
    DestinationEvidence,
    DestinationExtraction,
    literal_endpoint,
)
from orchestrator.core.discovery.services import IGNORED, Service, owner

# A string names an imported symbol; a tuple contains finite literal URL candidates.
type Binding = str | tuple[str, ...] | None


def python_http(files: Mapping[str, str], services: tuple[Service, ...]) -> DestinationExtraction:
    destinations: list[DestinationEvidence] = []
    coverage: list[CoverageIssue] = []
    for file, text in sorted(files.items()):
        if not file.endswith(".py") or any(
            p in IGNORED or p.startswith(".") for p in PurePosixPath(file).parts[:-1]
        ):
            continue
        source = owner(file, services)
        if source is None:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            coverage.append(
                CoverageIssue(
                    CoverageReason.UNSUPPORTED_SOURCE,
                    file,
                    exc.lineno or 1,
                    "Python source cannot be parsed by the bounded urllib adapter.",
                )
            )
            continue

        def gap(node: ast.AST, detail: str, file: str = file) -> None:
            coverage.append(
                CoverageIssue(CoverageReason.UNSUPPORTED, file, getattr(node, "lineno", 1), detail)
            )

        def qualified(node: ast.AST, env: dict[str, Binding]) -> str | None:
            if isinstance(node, ast.Name):
                value = env.get(node.id)
                return value if isinstance(value, str) else None
            if isinstance(node, ast.Attribute):
                base = qualified(node.value, env)
                return f"{base}.{node.attr}" if base else None
            return None

        def value(node: ast.AST, env: dict[str, Binding], depth: int = 0) -> tuple[str, ...]:
            if depth > 16:
                return ()
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                return (node.value,) if len(node.value) <= 1048576 else ()
            if isinstance(node, ast.Name):
                bound = env.get(node.id)
                return bound if isinstance(bound, tuple) else ()
            if isinstance(node, ast.IfExp):
                a, b = value(node.body, env, depth + 1), value(node.orelse, env, depth + 1)
                merged = tuple(dict.fromkeys((*a, *b)))
                return merged if a and b and len(merged) <= 8 else ()
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                a, b = value(node.left, env, depth + 1), value(node.right, env, depth + 1)
                if (
                    not b
                    and a
                    and all(literal_endpoint(v) and "/" in v.split("://", 1)[1] for v in a)
                ):
                    return tuple(v + "{maze_dynamic}" for v in a)
                merged = tuple(
                    dict.fromkeys(x + y for x in a for y in b if len(x) + len(y) <= 1048576)
                )
                return (
                    merged
                    if a
                    and b
                    and len(merged) <= 8
                    and all(len(x) + len(y) <= 1048576 for x in a for y in b)
                    else ()
                )
            if isinstance(node, ast.Call) and qualified(node.func, env) == "urllib.request.Request":
                argument = (
                    node.args[0]
                    if node.args
                    else next((k.value for k in node.keywords if k.arg == "url"), None)
                )
                return value(argument, env, depth + 1) if argument else ()
            return ()

        imported_http_names = {
            alias.asname or alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module == "urllib.request"
            for alias in node.names
            if alias.name in {"urlopen", "Request"}
        }

        imported_http_names.update(
            alias.asname or alias.name.split(".")[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
            if alias.name.startswith("urllib")
        )

        def expression_nodes(node: ast.AST) -> Iterator[ast.AST]:
            if isinstance(
                node, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
            ):
                gap(
                    node, "Python expression-local scopes are outside bounded urllib qualification."
                )
                return
            yield node
            for child in ast.iter_child_nodes(node):
                yield from expression_nodes(child)

        def calls(
            node: ast.AST,
            env: dict[str, Binding],
            file: str = file,
            source: str | None = source,
            imported_http_names: set[str] = imported_http_names,
        ) -> None:
            nodes = tuple(expression_nodes(node))
            for mutation in nodes:
                if isinstance(mutation, ast.NamedExpr):
                    assign(mutation.target, None, env)
                    gap(
                        mutation,
                        "Python assignment-expression mutation leaves reaching definitions unresolved.",
                    )
            for call in nodes:
                if not isinstance(call, ast.Call):
                    continue
                name = qualified(call.func, env)
                if name != "urllib.request.urlopen":
                    root = call.func
                    while isinstance(root, ast.Attribute):
                        root = root.value
                    if (
                        isinstance(root, ast.Name)
                        and root.id in imported_http_names
                        and name is None
                    ):
                        gap(call, "Shadowed urllib symbol cannot establish a qualified HTTP call.")
                    continue
                argument = (
                    call.args[0]
                    if call.args
                    else next((k.value for k in call.keywords if k.arg == "url"), None)
                )
                values = value(argument, env) if argument else ()
                accepted = [v for v in values if literal_endpoint(v)]
                for destination in accepted:
                    destinations.append(
                        DestinationEvidence(
                            file,
                            call.lineno,
                            call.col_offset + 1,
                            destination,
                            "python-urllib-call",
                            source,
                        )
                    )
                if not values or len(accepted) != len(values):
                    gap(
                        call,
                        "Qualified urllib HTTP call has unknown authority/port, unknown reaching definitions or exceeds eight alternatives.",
                    )

        def assign(target: ast.AST, bound: Binding, env: dict[str, Binding]) -> None:
            if isinstance(target, ast.Name):
                env[target.id] = bound
            elif isinstance(target, (ast.Tuple, ast.List)):
                for element in target.elts:
                    assign(element, None, env)
            elif isinstance(target, ast.Attribute):
                root = target.value
                while isinstance(root, ast.Attribute):
                    root = root.value
                if isinstance(root, ast.Name):
                    env[root.id] = None

        def statements(nodes: list[ast.stmt], env: dict[str, Binding]) -> dict[str, Binding]:
            functions: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
            for node in nodes:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    functions.append(node)
                    env[node.name] = None
                elif isinstance(node, ast.ClassDef):
                    functions.extend(
                        child
                        for child in node.body
                        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                    )
                    env[node.name] = None
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        env[alias.asname or alias.name.split(".")[0]] = (
                            alias.name if alias.asname else alias.name.split(".")[0]
                        )
                elif isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        env[alias.asname or alias.name] = (
                            f"{node.module}.{alias.name}" if node.level == 0 else None
                        )
                elif isinstance(node, ast.If):
                    calls(node.test, env)
                    a = statements(node.body, dict(env))
                    b = statements(node.orelse, dict(env))
                    for key in a.keys() | b.keys():
                        left, right = a.get(key), b.get(key)
                        if isinstance(left, tuple) and isinstance(right, tuple) and left and right:
                            merged = tuple(dict.fromkeys((*left, *right)))
                            env[key] = merged if len(merged) <= 8 else None
                        else:
                            env[key] = left if left == right else None
                elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                    if node.value:
                        calls(node.value, env)
                    bound = value(node.value, env) if node.value else ()
                    for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                        assign(
                            target, bound or qualified(node.value, env) if node.value else None, env
                        )
                elif isinstance(node, ast.Expr):
                    calls(node.value, env)
                elif isinstance(node, (ast.Return, ast.Raise)):
                    calls(node, env)
                elif isinstance(
                    node,
                    (ast.For, ast.While, ast.With, ast.Try, ast.Match, ast.AugAssign, ast.Delete),
                ):
                    for child in ast.walk(node):
                        if isinstance(child, ast.Name) and isinstance(
                            child.ctx, (ast.Store, ast.Del)
                        ):
                            env[child.id] = None
                    gap(
                        node,
                        "Python control flow/mutation is outside bounded urllib reaching-definition analysis.",
                    )
            for function in functions:
                # Module/closure string bindings can change before a function is invoked.
                local: dict[str, Binding] = {
                    key: None if isinstance(bound, tuple) else bound for key, bound in env.items()
                }
                # Python local binding applies to the entire function, including preceding reads.
                for child in ast.walk(function):
                    if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
                        local[child.id] = None
                    elif isinstance(child, ast.arg):
                        local[child.arg] = None
                    elif isinstance(child, ast.Import):
                        for alias in child.names:
                            local[alias.asname or alias.name.split(".")[0]] = None
                    elif isinstance(child, ast.ImportFrom):
                        for alias in child.names:
                            local[alias.asname or alias.name] = None
                statements(function.body, local)
            return env

        statements(tree.body, {})
    return DestinationExtraction(tuple(dict.fromkeys(destinations)), tuple(dict.fromkeys(coverage)))
