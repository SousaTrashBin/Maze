"""Select bounded per-account caches on self-hosted runners; portable CI elsewhere."""

import argparse
import os
import shutil
import subprocess
import time
from pathlib import Path

LIMITS = {"downloads": 1024 * 1024**2, "builds": 512 * 1024**2}
UV_LIMIT = 2 * 1024**3
MAX_AGE = 30 * 24 * 60 * 60


def size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file() and not p.is_symlink())


def prune(directory: Path, limit: int, *, now: float | None = None) -> None:
    if not directory.is_dir() or directory.is_symlink():
        return
    now = time.time() if now is None else now
    entries = []
    for path in directory.iterdir():
        if path.is_symlink():
            path.unlink()
            continue
        entries.append(
            (path.stat().st_mtime, size(path) if path.is_dir() else path.stat().st_size, path)
        )
    total = sum(amount for _, amount, _ in entries)
    for modified, amount, path in sorted(entries):
        if total <= limit and now - modified <= MAX_AGE:
            continue
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()
        total -= amount


def configure(enabled: bool, environment: str) -> dict[str, str]:
    scoped = os.environ.get("MAZE_CI_CACHE_ROOT")
    scoped_root = Path(scoped) if scoped else None
    if scoped_root is not None:
        temporary = Path(os.environ["RUNNER_TEMP"]).resolve()
        if (
            not scoped_root.is_absolute()
            or scoped_root.is_symlink()
            or scoped_root.resolve() == temporary
            or not scoped_root.resolve().is_relative_to(temporary)
        ):
            raise ValueError("Scoped CI cache must be a private directory under RUNNER_TEMP")
        scoped_root = scoped_root.resolve()
    persistent = enabled and environment == "self-hosted" and scoped_root is None
    root = (
        scoped_root
        if scoped_root is not None
        else Path.home() / ".cache/maze-actions"
        if persistent
        else Path(os.environ["RUNNER_TEMP"]) / "maze-caches"
    )
    paths = {name: root / name for name in ("uv", "downloads", "builds")}
    if root.is_symlink() or any(path.is_symlink() for path in paths.values()):
        raise ValueError("CI cache directories must not be symbolic links")
    for path in paths.values():
        path.mkdir(parents=True, exist_ok=True)
    if persistent:
        for name, limit in LIMITS.items():
            prune(paths[name], limit)
    values = {name: str(path) for name, path in paths.items()}
    values.update(
        remote=str(enabled and not persistent and scoped_root is None).lower(),
        persistent=str(persistent).lower(),
    )
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as stream:
        for name, value in values.items():
            stream.write(f"{name}={value}\n")
    with Path(os.environ["GITHUB_ENV"]).open("a") as stream:
        if scoped_root is not None:
            stream.write(f"XDG_CACHE_HOME={scoped_root / 'xdg'}\n")
        stream.write(f"UV_CACHE_DIR={paths['uv']}\n")
        if enabled:
            stream.write(f"MAZE_DOWNLOAD_CACHE={paths['downloads']}\n")
            stream.write(f"MAZE_BUILD_CACHE={paths['builds']}\n")
        else:
            stream.write("MAZE_DOWNLOAD_CACHE=\nMAZE_BUILD_CACHE=\n")
    print(
        f"CI caches: {'scoped local' if scoped_root is not None else 'persistent local' if persistent else 'job-local'} at {root}"
    )
    return values


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("configure", "prune-uv"))
    parser.add_argument("--enabled", choices=("true", "false"), default="true")
    parser.add_argument(
        "--environment", default=os.environ.get("RUNNER_ENVIRONMENT", "github-hosted")
    )
    args = parser.parse_args()
    if args.command == "configure":
        configure(args.enabled == "true", args.environment)
    else:
        selected = os.environ.get("UV_CACHE_DIR")
        if not selected:
            return
        cache = Path(selected)
        if size(cache) > UV_LIMIT:
            subprocess.run(["uv", "cache", "prune"], check=True)
            if size(cache) > UV_LIMIT:
                subprocess.run(["uv", "cache", "clean"], check=True)


if __name__ == "__main__":
    main()
