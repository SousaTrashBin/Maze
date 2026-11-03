"""Read target contents once; source analyzers work on a disposable captured copy."""

import hashlib
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

IGNORED = frozenset(
    {
        ".git",
        ".github",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".cache",
        ".gradle",
        ".idea",
        ".maze-preparation",
        "target",
        "build",
        "dist",
        ".pytest_cache",
    }
)
BINARY_SUFFIXES = frozenset(
    {
        ".class",
        ".jar",
        ".war",
        ".ear",
        ".zip",
        ".gz",
        ".pdf",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".ico",
        ".woff",
        ".woff2",
        ".ttf",
        ".mp4",
        ".mp3",
        ".so",
        ".dylib",
        ".exe",
        ".dll",
        ".pyc",
    }
)


@dataclass(frozen=True, slots=True)
class CapturedInputs:
    files: Mapping[str, bytes]
    fingerprint: str
    revision: str
    name: str
    repository_url: str | None = None

    @property
    def text(self) -> Mapping[str, str]:
        return MappingProxyType(
            {
                name: content.decode("utf-8")
                for name, content in self.files.items()
                if b"\0" not in content
            }
        )

    def materialize(self, directory: Path) -> None:
        for name, content in self.files.items():
            destination = directory / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content)


def _inventory(root: Path) -> dict[str, tuple[int, int, int, int, int]]:
    result = {}
    for directory, children, names in root.walk():
        children[:] = sorted(name for name in children if name not in IGNORED)
        for name in (*children, *names):
            path = directory / name
            if path.is_symlink():
                raise ValueError(f"Symbolic links are unsupported: {path.relative_to(root)}")
        for name in sorted(names):
            path = directory / name
            if path.suffix.lower() in BINARY_SUFFIXES or not path.is_file():
                continue
            stat = path.stat()
            result[path.relative_to(root).as_posix()] = (
                stat.st_dev,
                stat.st_ino,
                stat.st_size,
                stat.st_mtime_ns,
                stat.st_ctime_ns,
            )
    return result


def _git(root: Path, *args: str) -> str | None:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    return result.stdout.strip() or None if result.returncode == 0 else None


def capture(root: Path) -> CapturedInputs:
    root = root.resolve()
    if not root.is_dir():
        raise ValueError("Source directory does not exist")
    before = _inventory(root)
    files = {}
    digest = hashlib.sha256()
    for name in sorted(before):
        content = (root / name).read_bytes()
        files[name] = content
        digest.update(name.encode() + b"\0")
        digest.update(hashlib.sha256(content).digest())
    if _inventory(root) != before:
        raise ValueError("Source changed while capturing inputs; retry on a stable checkout")
    revision = _git(root, "rev-parse", "HEAD") or "unknown"
    remote = _git(root, "config", "--get", "remote.origin.url")
    if remote and ("@" in remote or not remote.startswith("https://")):
        remote = None
    return CapturedInputs(MappingProxyType(files), digest.hexdigest(), revision, root.name, remote)
