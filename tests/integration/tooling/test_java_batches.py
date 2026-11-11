"""Real Java workers must preserve source ownership across reused JVM jobs."""

import json
import tempfile
import unittest
from pathlib import Path

from orchestrator.core.tooling.execution import Execution, execution_scope
from orchestrator.core.tooling.toolchain import run_tool, run_tool_batch


class JavaBatchIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_named_types_remain_isolated_in_each_analyzer(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for name, field in (("first", "alpha"), ("second", "beta")):
                java = root / name / "src/main/java/demo"
                java.mkdir(parents=True)
                (java / "Payload.java").write_text(
                    f"package demo; public class Payload {{ public String {field}; }}"
                )
                (java / "Api.java").write_text(
                    "package demo;\n"
                    "import org.springframework.web.bind.annotation.RestController;\n"
                    "import org.springframework.web.bind.annotation.GetMapping;\n"
                    "@RestController public class Api {\n"
                    f'  @GetMapping("/{name}") public Payload get() {{ return null; }}\n'
                    "}\n"
                )

            for tool in ("javaparser", "autooas"):
                with self.subTest(tool=tool), execution_scope(Execution(workers=1)):
                    jobs = tuple(
                        (str(root / name),)
                        if tool == "javaparser"
                        else (str(root), "spring", "/", "default", f"{name}/src/main/java")
                        for name in ("first", "second")
                    )
                    first, second = [json.loads(await run_tool(tool, *job)) for job in jobs]
                    self.assertIn("alpha", json.dumps(first))
                    self.assertIn("beta", json.dumps(second))
                    self.assertNotIn("alpha", json.dumps(second))
                    batched = await run_tool_batch(tool, (jobs[0], jobs[1], jobs[0]))
                    self.assertEqual([json.loads(row) for row in batched], [first, second, first])
