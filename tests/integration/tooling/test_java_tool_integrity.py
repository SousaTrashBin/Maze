"""Every source module and installed Java class belongs to the pinned helper identity."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.tooling import toolchain
from orchestrator.core.tooling.errors import ScanError
from orchestrator.core.tooling.java_helpers import JAVA_HELPERS
from orchestrator.core.tooling.toolchain import ROOT, TOOLS, run_tool_batch, tool_command


class JavaToolIntegrityTests(unittest.TestCase):
    def test_non_entry_sources_and_classes_cannot_reuse_an_installation(self):
        lock = json.loads((ROOT / "toolchain.lock.json").read_text())
        for helper in JAVA_HELPERS:
            with self.subTest(helper=helper.name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                tools = root / ".tools"
                tools.mkdir()
                shutil.copytree(ROOT / "tools/java", root / "tools/java")
                shutil.copyfile(ROOT / "toolchain.lock.json", root / "toolchain.lock.json")
                shutil.copyfile(TOOLS / "installation.json", tools / "installation.json")
                shutil.copytree(helper.classes(TOOLS), helper.classes(tools))
                (tools / "lib").mkdir()
                for entry in lock[helper.name]["jars"]:
                    (tools / "lib" / entry["name"]).symlink_to(TOOLS / "lib" / entry["name"])
                with (
                    patch("orchestrator.core.tooling.toolchain.ROOT", root),
                    patch("orchestrator.core.tooling.toolchain.TOOLS", tools),
                ):
                    command = tool_command(helper.name)
                    self.assertEqual(command[-1], helper.entry_point)
                    self.assertIn(str(helper.classes(tools)), command[command.index("-cp") + 1])
                    # Extracted module edits/additions/deletions all require recompilation.
                    source = helper.sources(root)[1]
                    source_bytes = source.read_bytes()
                    source.write_bytes(source_bytes + b"\n// changed extracted module\n")
                    with self.assertRaises(ScanError):
                        tool_command(helper.name)
                    source.unlink()
                    with self.assertRaises(ScanError):
                        tool_command(helper.name)
                    source.write_bytes(source_bytes)
                    extra_source = source.with_name("AdditionalModule.java")
                    extra_source.write_text("// additional helper source\n")
                    with self.assertRaises(ScanError):
                        tool_command(helper.name)
                    extra_source.unlink()
                    self.assertEqual(tool_command(helper.name), command)
                    # A helper class other than the launcher is part of the binary identity.
                    compiled = next((helper.classes(tools) / "maze").rglob("*.class"))
                    class_bytes = compiled.read_bytes()
                    compiled.write_bytes(class_bytes + b"changed bytecode")
                    with self.assertRaises(ScanError):
                        tool_command(helper.name)
                    compiled.unlink()
                    with self.assertRaises(ScanError):
                        tool_command(helper.name)
                    compiled.write_bytes(class_bytes)
                    extra_class = compiled.with_name("AdditionalClass.class")
                    extra_class.write_bytes(b"unregistered bytecode")
                    with self.assertRaises(ScanError):
                        tool_command(helper.name)
                    extra_class.unlink()
                    self.assertEqual(tool_command(helper.name), command)

    def test_java_helper_fingerprints_survive_relocation(self):
        for helper in JAVA_HELPERS:
            with self.subTest(helper=helper.name), tempfile.TemporaryDirectory() as directory:
                relocated = Path(directory)
                shutil.copytree(ROOT / "tools/java", relocated / "tools/java")
                shutil.copytree(helper.classes(TOOLS), helper.classes(relocated / ".tools"))
                self.assertEqual(
                    helper.source_fingerprint(ROOT), helper.source_fingerprint(relocated)
                )
                self.assertEqual(
                    helper.class_fingerprint(TOOLS), helper.class_fingerprint(relocated / ".tools")
                )


class JvmOutputTests(unittest.IsolatedAsyncioTestCase):
    async def test_jvm_output_cannot_corrupt_batch_results(self):
        # JVM output on stdout ahead of the helper's JSON (in CI a unified-log warning such as
        # "[0.003s][warning]...") failed whole batches. PrintFlagsFinal is deterministic VM output.
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "src/main/java/sample"
            source.mkdir(parents=True)
            (source / "Client.java").write_text("package sample;\nclass Client {}\n")
            noisy = "-XX:+PrintFlagsFinal"
            with patch(
                "orchestrator.core.tooling.toolchain.JVM_OUTPUT_TO_STDERR",
                (*toolchain.JVM_OUTPUT_TO_STDERR, noisy),
            ):
                (payload,) = await run_tool_batch("javaparser", ((directory,),))
            self.assertIsInstance(json.loads(payload), dict)
            with (
                patch("orchestrator.core.tooling.toolchain.JVM_OUTPUT_TO_STDERR", (noisy,)),
                self.assertRaises(ScanError),
            ):
                await run_tool_batch("javaparser", ((directory,),))
        command = tool_command("javaparser")
        self.assertIn("-Xlog:all=warning:stderr", command)
        self.assertLess(command.index("-XX:+DisplayVMOutputToStderr"), command.index("-cp"))
