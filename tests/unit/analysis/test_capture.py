"""A captured input is stable and never rereads the original checkout."""

import hashlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.capture import _read_input, capture
from orchestrator.core.tooling.errors import ScanError


class CaptureTests(unittest.TestCase):
    def test_legacy_properties_are_captured_as_utf8_without_changing_the_source(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "source"
            root.mkdir()
            content = b"welcome=Gr\xfc\xdf Gott\r\n"
            (root / "messages_de.properties").write_bytes(content)
            (root / "binary.properties").write_bytes(b"\xff\x81\x01")
            (root / "Broken.java").write_bytes(b"// \xff")
            captured = capture(root)
            expected = content.decode("iso-8859-1").encode()
            self.assertEqual(captured.text["messages_de.properties"], "welcome=Grüß Gott\r\n")
            self.assertEqual(captured.files["messages_de.properties"], expected)
            self.assertEqual(
                captured.file_hashes["messages_de.properties"], hashlib.sha256(expected).hexdigest()
            )
            self.assertEqual(
                {issue.file for issue in captured.coverage}, {"binary.properties", "Broken.java"}
            )
            destination = Path(temporary) / "captured"
            captured.materialize(destination)
            self.assertEqual((destination / "messages_de.properties").read_bytes(), expected)
            self.assertEqual((root / "messages_de.properties").read_bytes(), content)

    def test_known_binary_benchmark_resources_are_not_source_inputs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "Client.java").write_text("class Client {}")
            for name in (
                "file.odt",
                "architecture.odg",
                "notes.pages",
                "store.jks",
                "dump.bson",
                ".source.swp",
            ):
                (root / name).write_bytes(b"\0binary data")
            captured = capture(root)
            self.assertEqual(set(captured.files), {"Client.java"})
            self.assertEqual(captured.coverage, ())

    def test_contents_are_read_once_and_materialization_is_independent(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve() / "source"
            root.mkdir()
            source = root / "application.properties"
            source.write_text("public.setting=original\n")
            (root / "target").mkdir()
            (root / "target/Generated.java").write_text("generated input must be ignored")
            reads = []

            def read(path, size):
                reads.append(path)
                return _read_input(path, size)

            with patch("orchestrator.core.capture._read_input", read):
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
                "report.docx",
                "table.XLSX",
                "slides.PpTx",
                "font.otf",
                "font.EOT",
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
            reads = []

            def read(path, size):
                reads.append(path)
                return _read_input(path, size)

            with patch("orchestrator.core.capture._read_input", read):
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
            original_write = Path.write_bytes
            reads, writes = [], []

            def read(path, size):
                reads.append(path.relative_to(root).as_posix())
                return _read_input(path, size)

            def write(path, content):
                writes.append((path.relative_to(destination).as_posix(), content))
                return original_write(path, content)

            destination = Path(temporary) / "captured"
            with (
                patch("orchestrator.core.capture._read_input", read),
                patch.object(Path, "write_bytes", write),
            ):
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

            def changing_read(path, size):
                content = _read_input(path, size)
                path.write_text("after\n")
                return content

            with patch("orchestrator.core.capture._read_input", changing_read):
                with self.assertRaisesRegex(ValueError, "changed while capturing"):
                    capture(root)

    def test_build_output_is_skipped_but_same_named_packages_are_captured(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in (
                "shop/src/main/java/com/acme/build/Builds.java",
                "shop/src/main/java/com/acme/target/Targets.java",
                "shop/src/main/java/com/acme/dist/Dist.java",
                "shop/build/classes/Builds.java",
                "shop/target/generated/Targets.java",
                "dist/bundle.js",
            ):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text("class X {}\n")
            self.assertEqual(
                sorted(capture(root).files),
                [
                    "shop/src/main/java/com/acme/build/Builds.java",
                    "shop/src/main/java/com/acme/dist/Dist.java",
                    "shop/src/main/java/com/acme/target/Targets.java",
                ],
            )

    def test_symbolic_link_is_rejected_before_reading(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for name in ("application.properties", "ignored.log", ".DS_Store", "._Client.java"):
                with self.subTest(name=name):
                    path = root / name
                    path.symlink_to(root.parent / "outside")
                    with patch.object(Path, "open", side_effect=AssertionError("No reads")):
                        with self.assertRaisesRegex(ValueError, "Symbolic links"):
                            capture(root)
                    path.unlink()

    def test_optional_git_probe_failures_do_not_prevent_capture(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / "application.properties").write_text("setting=valid")
            failures = (
                FileNotFoundError("git unavailable"),
                PermissionError("git inaccessible"),
                subprocess.TimeoutExpired("git", 10),
                subprocess.CalledProcessError(1, "git"),
                UnicodeDecodeError("utf-8", b"secret\xff", 6, 7, "invalid"),
            )
            for failure in failures:
                with (
                    self.subTest(failure=type(failure).__name__),
                    patch("orchestrator.core.capture.subprocess.run", side_effect=failure) as probe,
                ):
                    captured = capture(root)
                    self.assertEqual(captured.revision, "unavailable")
                    self.assertEqual(captured.text["application.properties"], "setting=valid")
                    self.assertFalse(captured.coverage)
                    probe.assert_called_once()
                    self.assertEqual(
                        probe.call_args.args[0], ["git", "-C", str(root), "rev-parse", "HEAD"]
                    )
            with patch(
                "orchestrator.core.capture.subprocess.run",
                return_value=subprocess.CompletedProcess("git", 1, "", "secret"),
            ):
                self.assertEqual(capture(root).revision, "unavailable")
            revision = "a" * 40
            with patch(
                "orchestrator.core.capture.subprocess.run",
                return_value=subprocess.CompletedProcess("git", 0, revision + "\n", ""),
            ) as probe:
                captured = capture(root)
            self.assertEqual(captured.revision, revision)
            probe.assert_called_once()
            self.assertEqual(probe.call_args.args[0], ["git", "-C", str(root), "rev-parse", "HEAD"])

    def test_unusable_text_keeps_bytes_hashes_and_safe_relative_coverage(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "source"
            root.mkdir()
            inputs = {
                "Client.java": b"private-secret-\xff",
                "config.properties": b"password=private-secret\0binary",
                "valid.txt": "valid olá".encode(),
            }
            for name, content in inputs.items():
                (root / name).write_bytes(content)
            (root / "notes.md").write_bytes(b"unrelated Latin-1: \xff")
            captured = capture(root)
            self.assertEqual(captured.files, inputs)
            self.assertEqual(captured.text, {"valid.txt": "valid olá"})
            self.assertIs(captured.text, captured.text)
            self.assertEqual(
                {g.file for g in captured.coverage}, {"Client.java", "config.properties"}
            )
            self.assertTrue(all(g.line == 1 for g in captured.coverage))
            self.assertNotIn("private-secret", str(captured.coverage))
            self.assertNotIn(str(root), str(captured.coverage))
            with self.assertRaises(TypeError):
                captured.text["Client.java"] = "invented"
            destination = Path(temporary) / "snapshot"
            captured.materialize(destination)
            for name, content in inputs.items():
                self.assertEqual((destination / name).read_bytes(), content)
                self.assertEqual(captured.file_hashes[name], hashlib.sha256(content).hexdigest())

    def test_undecodable_non_analyzed_assets_are_excluded_without_failing(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            assets = {
                "broker/kahadb/db.data": b"\x00\x01kahadb",
                "broker/kahadb/lock": b"\x00",
                "web/static/vendor/FileAPI.min.js": b"var a='\xff\xfe';",
                "web/src/main/webapp/about.jsp": "Caf\xe9 page".encode("iso-8859-1"),
            }
            failing = {"orders/src/main/java/Client.java": b'class Client { String s = "\xff"; }'}
            for name, content in {**assets, **failing}.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_bytes(content)
            for name in ("charts/app-1.0.0.tgz", "ui/player.swf"):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_bytes(b"\x1f\x8b\x00binary")
            captured = capture(root)
            self.assertEqual({gap.file for gap in captured.excluded}, set(assets))
            self.assertEqual({gap.file for gap in captured.coverage}, set(failing))
            self.assertEqual(set(captured.files), {*assets, *failing})

    def test_source_read_errors_are_not_optional_metadata_failures(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "Client.java").write_text("class Client {}")
            with patch.object(Path, "open", side_effect=PermissionError("source unavailable")):
                with self.assertRaises(PermissionError):
                    capture(root)

    def test_walk_errors_are_fatal(self):
        with tempfile.TemporaryDirectory() as temporary:
            with (
                patch.object(os, "scandir", side_effect=PermissionError("directory unavailable")),
                self.assertRaises(PermissionError),
            ):
                capture(Path(temporary))

    def test_capture_limits_are_checked_before_reading(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "asset").write_bytes(b"12345")
            source = root / "app.py"
            source.write_bytes(b"1234")
            with patch("orchestrator.core.capture.MAX_FILE_BYTES", 4):
                captured = capture(root)
                self.assertEqual(captured.files, {"app.py": b"1234"})
                self.assertEqual([issue.file for issue in captured.excluded], ["asset"])
                source.write_bytes(b"12345")
                with self.assertRaisesRegex(ScanError, "16 MiB per-file limit"):
                    capture(root)
            for limit, message in (
                ("MAX_TOTAL_BYTES", "512 MiB total input limit"),
                ("MAX_FILES", "100000-file input limit"),
            ):
                with (
                    self.subTest(limit=limit),
                    patch(f"orchestrator.core.capture.{limit}", 1),
                    patch.object(Path, "open", side_effect=AssertionError("No reads")),
                    self.assertRaisesRegex(ScanError, message),
                ):
                    capture(root)

    def test_excessive_yaml_aliases_fail_capture(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "settings.yaml").write_text(
                "settings: &settings {path: /items}\ncopy: *settings\n"
            )
            with (
                patch("orchestrator.core.yaml_input.MAX_ALIAS_NODES", 2),
                self.assertRaisesRegex(ScanError, "YAML alias expansion"),
            ):
                capture(root)
