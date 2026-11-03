"""Cache hits preserve integrity, invalidate stale builds, and respect disk budgets."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import build_cache, ci_cache


class CompiledCacheTests(unittest.TestCase):
    def test_verified_restore_removes_stale_outputs_and_rejects_corruption(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, destination, cache = root / "source", root / "restored", root / "cache"
            source.mkdir()
            (source / "Helper.class").write_bytes(b"compiled output")
            inputs = {"source": "revision", "jdk": "21", "lock": "locked", "profile": "runtime"}
            key = build_cache.build_key("helper", inputs)
            build_cache.store(cache, key, source)
            destination.mkdir()
            (destination / "Removed.class").write_bytes(b"stale")
            self.assertTrue(build_cache.restore(cache, key, destination))
            self.assertEqual([p.name for p in destination.iterdir()], ["Helper.class"])
            for changed in ("source", "jdk", "lock", "profile"):
                stale = build_cache.build_key("helper", {**inputs, changed: "changed"})
                self.assertFalse(build_cache.restore(cache, stale, destination))
            (cache / key / "outputs/Helper.class").write_bytes(b"corrupt")
            self.assertFalse(build_cache.restore(cache, key, destination))
            build_cache.store(cache, key, source)
            self.assertTrue(build_cache.restore(cache, key, destination))

    def test_linked_outputs_are_not_restored(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            outside = root / "outside"
            outside.mkdir()
            (outside / "Helper.class").write_bytes(b"outside")
            entry = root / "cache/key"
            entry.mkdir(parents=True)
            (entry / "outputs").symlink_to(outside, target_is_directory=True)
            self.assertFalse(build_cache.restore(root / "cache", "key", root / "destination"))


class CiCacheTests(unittest.TestCase):
    def test_local_remote_and_disabled_cache_selection(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                patch("scripts.ci_cache.Path.home", return_value=root / "home"),
                patch.dict(
                    os.environ,
                    {
                        "RUNNER_TEMP": str(root / "temp"),
                        "GITHUB_OUTPUT": str(root / "outputs"),
                        "GITHUB_ENV": str(root / "environment"),
                    },
                ),
            ):
                local = ci_cache.configure(True, "self-hosted")
                self.assertEqual(local["remote"], "false")
                self.assertTrue(Path(local["uv"]).is_relative_to(root / "home"))
                remote = ci_cache.configure(True, "github-hosted")
                self.assertEqual(remote["remote"], "true")
                self.assertTrue(Path(remote["uv"]).is_relative_to(root / "temp"))
                disabled = ci_cache.configure(False, "self-hosted")
                self.assertEqual(disabled["persistent"], "false")
                self.assertTrue(
                    (root / "environment")
                    .read_text()
                    .endswith("MAZE_DOWNLOAD_CACHE=\nMAZE_BUILD_CACHE=\n")
                )

    def test_scoped_evaluation_caches_do_not_touch_account_cache(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            cache = root / "runner" / "owned-cache"
            with patch.dict(
                os.environ,
                {
                    "RUNNER_TEMP": str(root / "runner"),
                    "MAZE_CI_CACHE_ROOT": str(cache),
                    "GITHUB_OUTPUT": str(root / "outputs"),
                    "GITHUB_ENV": str(root / "env"),
                },
                clear=True,
            ):
                with patch(
                    "scripts.ci_cache.Path.home", side_effect=AssertionError("Account cache read")
                ):
                    value = ci_cache.configure(True, "self-hosted")
                self.assertEqual(value["persistent"], "false")
                self.assertEqual(value["remote"], "false")
                self.assertTrue(Path(value["uv"]).is_relative_to(cache))
                self.assertIn("XDG_CACHE_HOME=" + str(cache / "xdg"), (root / "env").read_text())
                for invalid in (root / "elsewhere", root / "runner"):
                    os.environ["MAZE_CI_CACHE_ROOT"] = str(invalid)
                    with self.assertRaisesRegex(ValueError, "RUNNER_TEMP"):
                        ci_cache.configure(True, "self-hosted")

    def test_pruning_evicts_oldest_entries_without_following_links(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            cache = root / "cache"
            cache.mkdir()
            old, recent = cache / "old", cache / "recent"
            old.write_bytes(b"123456")
            recent.write_bytes(b"123456")
            os.utime(old, (100, 100))
            os.utime(recent, (200, 200))
            outside = root / "outside"
            outside.write_bytes(b"keep")
            (cache / "link").symlink_to(outside)
            ci_cache.prune(cache, 10, now=300)
            self.assertFalse(old.exists())
            self.assertTrue(recent.exists())
            self.assertEqual(outside.read_bytes(), b"keep")
            ci_cache.prune(cache, 10, now=ci_cache.MAX_AGE + 301)
            self.assertEqual(list(cache.iterdir()), [])

    def test_package_pruning_keeps_cache_when_prune_reclaims_enough(self):
        with (
            patch("sys.argv", ["ci_cache", "prune-uv"]),
            patch.dict(os.environ, {"UV_CACHE_DIR": "/unused"}),
            patch("scripts.ci_cache.size", side_effect=[ci_cache.UV_LIMIT + 1, 0]),
            patch("scripts.ci_cache.subprocess.run") as run,
        ):
            ci_cache.main()
        run.assert_called_once_with(["uv", "cache", "prune"], check=True)
