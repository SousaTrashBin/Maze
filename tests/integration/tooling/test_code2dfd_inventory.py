"""Installed Code2DFD inventories are scoped, preserve reads/errors and isolate results."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from orchestrator.core.tooling.toolchain import tool_command


class Code2DFDInventoryTests(unittest.TestCase):
    def test_search_parity_read_reuse_cleanup_and_repository_isolation(self):
        command = tool_command("code2dfd")
        script = r"""
import json, sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
import core.file_interaction as fi
import maze_headless as headless
import tmp.tmp as tmp
root = Path(sys.argv[2])
first, second = root / "first", root / "second"
for directory, content in ((first, "alpha\nbeta\n"), (second, "gamma\n")):
    directory.mkdir()
    (directory / "source.java").write_text(content)
tmp.tmp_config.clear()
tmp.tmp_config.add_section("Repository")
tmp.tmp_config.set("Repository", "local_path", str(first))
expected = fi.search_keywords(["alpha", "beta", "["])
reads = []
original = Path.read_text
def read(path, *args, **kwargs):
    reads.append(str(path))
    return original(path, *args, **kwargs)
with patch.object(Path, "read_text", read):
    with fi.source_inventory():
        assert fi.search_keywords(["alpha", "beta", "["]) == expected
        result = fi.search_keywords("alpha")
        result[0]["content"].clear()
        assert fi.search_keywords("alpha")[0]["content"] == ["alpha\n", "beta\n"]
        assert fi.get_file_as_lines("source.java")[0]["content"] == ["alpha\n", "beta\n"]
        with fi.source_inventory():
            assert fi.search_keywords("beta")
        assert fi.search_keywords("alpha")
assert len(reads) == 3, reads
(first / "source.java").write_text("changed\n")
assert not fi.search_keywords("alpha")
with fi.source_inventory():
    assert fi.search_keywords("changed")
try:
    with fi.source_inventory():
        raise RuntimeError("forced cleanup")
except RuntimeError:
    pass
tmp.tmp_config.set("Repository", "local_path", str(second))
with fi.source_inventory():
    assert not fi.search_keywords("changed")
    assert fi.search_keywords("gamma")
    with patch.object(Path, "read_text", side_effect=PermissionError("unreadable")):
        # A failed read is not converted into a cached successful absence.
        (second / "another.java").write_text("new\n")
        with fi.source_inventory():
            try:
                fi.search_keywords("anything")
            except PermissionError:
                pass
            else:
                raise AssertionError("Read error swallowed")
# The public headless entry point establishes and clears its inventory on failure.
with patch.object(headless, "DFD_extraction", side_effect=RuntimeError("forced extraction failure")):
    try:
        headless.analyze(first)
    except RuntimeError:
        pass
    else:
        raise AssertionError("Extraction error swallowed")
(first / "source.java").write_text("after_failure\n")
assert fi.search_keywords("after_failure")
print(json.dumps({"reads": len(reads), "parity": True, "isolation": True}))
"""
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                (*command[:-1], "-c", script, str(Path(command[-1]).parent), directory),
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"reads": 3, "parity": True, "isolation": True})
