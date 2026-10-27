"""Content-identified compiled outputs; runtime installation metadata stays local."""

import hashlib
import json
import shutil
import tempfile
from pathlib import Path


def build_key(component: str, inputs: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps([1, component, inputs], sort_keys=True).encode()).hexdigest()


def tree_digest(directory: Path) -> str:
    digest = hashlib.sha256()
    files = 0
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise ValueError("Compiled cache must not contain symbolic links")
        if path.is_file():
            digest.update(path.relative_to(directory).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
            files += 1
    if not files:
        raise ValueError("Compiled cache is empty")
    return digest.hexdigest()


def restore(cache: Path | None, key: str, destination: Path) -> bool:
    if cache is None:
        return False
    entry = cache / key
    try:
        if entry.is_symlink() or (entry / "outputs").is_symlink():
            return False
        receipt = json.loads((entry / "receipt.json").read_text())
        if receipt != {"key": key, "digest": tree_digest(entry / "outputs")}:
            return False
        if destination.is_symlink():
            destination.unlink()
        elif destination.exists():
            shutil.rmtree(destination)
        shutil.copytree(entry / "outputs", destination)
        entry.touch()
        print(f"Compiled cache hit: {key[:12]}")
        return True
    except (OSError, ValueError, TypeError):
        return False


def store(cache: Path | None, key: str, source: Path) -> None:
    if cache is None:
        return
    cache.mkdir(parents=True, exist_ok=True)
    digest = tree_digest(source)
    with tempfile.TemporaryDirectory(prefix=".build-", dir=cache) as temporary:
        staging = Path(temporary) / "entry"
        staging.mkdir()
        shutil.copytree(source, staging / "outputs")
        (staging / "receipt.json").write_text(json.dumps({"key": key, "digest": digest}))
        entry = cache / key
        if entry.is_symlink():
            entry.unlink()
        elif entry.exists():
            shutil.rmtree(entry)
        staging.replace(entry)
