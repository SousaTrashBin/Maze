"""A captured input is stable and never rereads the original checkout."""

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.capture import capture


class CaptureTests(unittest.TestCase):
    def test_contents_are_read_once_and_materialization_is_independent(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve() / "source"
            root.mkdir()
            source = root / "application.properties"
            source.write_text("public.setting=original\n")
            (root / "target").mkdir()
            (root / "target/Generated.java").write_text("generated input must be ignored")
            original = Path.read_bytes
            reads = []

            def read(path):
                reads.append(path)
                return original(path)

            with patch.object(Path, "read_bytes", read):
                captured = capture(root)
            self.assertEqual(reads, [source])
            source.write_text("public.setting=changed\n")
            destination = Path(temporary) / "captured"
            captured.materialize(destination)
            self.assertEqual(captured.text["application.properties"], "public.setting=original\n")
            self.assertEqual((destination / source.name).read_text(), captured.text[source.name])
            self.assertEqual(
                captured.file_hashes,
                {source.name: hashlib.sha256((destination / source.name).read_bytes()).hexdigest()},
            )
            self.assertNotEqual(capture(root).fingerprint, captured.fingerprint)
            with self.assertRaises(TypeError):
                captured.files["new"] = b"mutation"
            with self.assertRaises(TypeError):
                captured.file_hashes["new"] = "mutation"

    def test_irrelevant_files_are_not_read_materialized_or_fingerprinted(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve() / "source"
            root.mkdir()
            source = root / "Client.java"
            source.write_text("class Client {}")
            before = capture(root)
            for name in (
                "image.png",
                "Api.class",
                "node_modules/dependency/package.json",
                "build/Generated.java",
                "dist/Generated.ts",
                "large.LOG",
                "README.md",
                "notes.rst",
                "measurements.csv",
                "table.tsv",
                ".DS_Store",
                "._Client.java",
                "project.iml",
                "project.ipr",
                "project.iws",
                ".vscode/settings.json",
                ".idea/workspace.xml",
                ".vs/settings.json",
            ):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"unrelated\n" * 100_000 if name == "large.LOG" else b"unrelated")
            original = Path.read_bytes
            reads = []

            def read(path):
                reads.append(path)
                return original(path)

            with patch.object(Path, "read_bytes", read):
                captured = capture(root)
                destination = Path(temporary) / "captured"
                captured.materialize(destination)
                self.assertEqual(captured.text, {"Client.java": "class Client {}"})
            self.assertEqual(reads, [source])
            self.assertEqual(captured.fingerprint, before.fingerprint)
            self.assertEqual(captured.file_hashes, before.file_hashes)
            self.assertEqual(
                {
                    p.relative_to(destination).as_posix()
                    for p in destination.rglob("*")
                    if p.is_file()
                },
                {"Client.java"},
            )

    def test_contracts_extensionless_inputs_and_unsupported_sources_are_retained(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve() / "source"
            root.mkdir()
            inputs = {
                name: b"source/configuration/contract text\n"
                for name in (
                    "docs/openapi.yaml",
                    "docs/contracts/api.json",
                    "docs/service.proto",
                    "pom.xml",
                    "build.gradle",
                    "build.gradle.kts",
                    "package.json",
                    "application.properties",
                    "compose.yml",
                    "deployment.yaml",
                    "Dockerfile",
                    ".env",
                    "settings",
                    "unknown.custom",
                    "Client.java",
                    "Client.kt",
                    "Client.scala",
                    "client.py",
                    "client.go",
                    "client.rs",
                    "client.js",
                    "client.jsx",
                    "client.mjs",
                    "client.cjs",
                    "client.ts",
                    "client.tsx",
                    "client.mts",
                    "client.cts",
                    "Client.cs",
                )
            }
            for name, content in inputs.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            original_read, original_write = Path.read_bytes, Path.write_bytes
            reads, writes = [], []

            def read(path):
                reads.append(path.relative_to(root).as_posix())
                return original_read(path)

            def write(path, content):
                writes.append((path.relative_to(destination).as_posix(), content))
                return original_write(path, content)

            destination = Path(temporary) / "captured"
            with patch.object(Path, "read_bytes", read), patch.object(Path, "write_bytes", write):
                captured = capture(root)
                captured.materialize(destination)
            self.assertEqual(sorted(reads), sorted(inputs))
            self.assertEqual(sorted(writes), sorted(inputs.items()))
            self.assertEqual(captured.files, inputs)
            self.assertEqual(
                captured.file_hashes,
                {name: hashlib.sha256(content).hexdigest() for name, content in inputs.items()},
            )
            fingerprint = hashlib.sha256()
            for name in sorted(inputs):
                fingerprint.update(name.encode() + b"\0")
                fingerprint.update(bytes.fromhex(captured.file_hashes[name]))
            self.assertEqual(captured.fingerprint, fingerprint.hexdigest())

    def test_detected_capture_mutation_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            source = root / "application.properties"
            source.write_text("before\n")
            original = Path.read_bytes

            def changing_read(path):
                content = original(path)
                path.write_text("after\n")
                return content

            with patch.object(Path, "read_bytes", changing_read):
                with self.assertRaisesRegex(ValueError, "changed while capturing"):
                    capture(root)

    def test_symbolic_link_is_rejected_before_reading(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for name in ("application.properties", "ignored.log", ".DS_Store", "._Client.java"):
                with self.subTest(name=name):
                    path = root / name
                    path.symlink_to(root.parent / "outside")
                    with patch.object(Path, "read_bytes", side_effect=AssertionError("No reads")):
                        with self.assertRaisesRegex(ValueError, "Symbolic links"):
                            capture(root)
                    path.unlink()
