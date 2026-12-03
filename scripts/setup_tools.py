"""Install checksum-pinned analyzer tools; never read or build a target application."""

import argparse
import hashlib
import http.client
import io
import json
import os
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

from orchestrator.core.tooling.java_helpers import JAVA_HELPERS
from orchestrator.core.tooling.toolchain import source_tool_identity
from scripts import build_cache

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / ".tools"


def download(entry: dict[str, str], cache: Path | None = None) -> bytes:
    cached = cache / entry["sha256"] if cache is not None else None
    if cached is not None:
        cached.parent.mkdir(parents=True, exist_ok=True)
        if cached.is_file() and not cached.is_symlink():
            data = cached.read_bytes()
            if hashlib.sha256(data).hexdigest() == entry["sha256"]:
                cached.touch()
                return data
        cached.unlink(missing_ok=True)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(entry["url"], timeout=120) as response:
                data = response.read()
            break
        except (OSError, http.client.HTTPException) as error:
            print(f"Download attempt {attempt + 1} of 3 failed: {entry['url']}: {error}")
            if attempt == 2:
                raise
            time.sleep(5)
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError("Analyzer download checksum mismatch")
    if cached is not None:
        with tempfile.NamedTemporaryFile(dir=cached.parent, delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(data)
                stream.close()
                temporary.replace(cached)
            finally:
                temporary.unlink(missing_ok=True)
    return data


def jdk() -> Path:
    candidates = []
    if os.environ.get("JAVA_HOME"):
        candidates.append(Path(os.environ["JAVA_HOME"]) / "bin/java")
    if shutil.which("java"):
        candidates.append(Path(shutil.which("java") or ""))
    if platform.system() == "Darwin":
        for directory in (Path.home() / "Applications", Path("/Applications")):
            candidates.extend(sorted(directory.glob("*.app/Contents/jbr/Contents/Home/bin/java")))
    for executable in candidates:
        if executable.is_file() and executable.with_name("javac").is_file():
            probe = subprocess.run([str(executable), "-version"], capture_output=True)
            compiler = subprocess.run(
                [str(executable.with_name("javac")), "-version"], capture_output=True, text=True
            )
            match = re.search(r"javac (\d+)", compiler.stdout + compiler.stderr)
            if probe.returncode == 0 and compiler.returncode == 0 and match and int(match[1]) >= 21:
                return executable.resolve()
    raise RuntimeError("Install JDK 21+ or set JAVA_HOME to build the MAZE analyzers")


def install_source_archive(
    name: str, entry: dict[str, str], download_cache: Path | None = None
) -> Path:
    destination = TOOLS / name
    with tempfile.TemporaryDirectory(prefix="analyzer-install-", dir=TOOLS) as temporary:
        with tarfile.open(
            fileobj=io.BytesIO(download(entry, download_cache)), mode="r:gz"
        ) as archive:
            archive.extractall(temporary, filter="data")
        roots = tuple(Path(temporary).iterdir())
        if len(roots) != 1 or not roots[0].is_dir():
            raise ValueError("Unexpected analyzer source archive")
        if destination.exists():
            shutil.rmtree(destination)
        shutil.copytree(roots[0], destination)
    return destination


def patch_source(directory: Path, entry: dict[str, str]) -> None:
    payload = (ROOT / entry["path"]).read_bytes()
    if hashlib.sha256(payload).hexdigest() != entry["sha256"]:
        raise ValueError("Analyzer patch checksum mismatch")
    patch = json.loads(payload)
    source = directory / patch["file"]
    content = source.read_bytes()
    identity = hashlib.sha256(content).hexdigest()
    if identity == patch["after_sha256"]:
        return
    if identity != patch["before_sha256"]:
        raise ValueError("Analyzer source checksum mismatch")
    original, replacement = patch["original"].encode(), patch["replacement"].encode()
    updated = content.replace(original, replacement)
    if content.count(original) != 1 or hashlib.sha256(updated).hexdigest() != patch["after_sha256"]:
        raise ValueError("Analyzer patched source checksum mismatch")
    source.write_bytes(updated)


def install_autooas(
    entry: dict[str, Any],
    java: Path,
    download_cache: Path | None = None,
    compiled_cache: Path | None = None,
    context: dict[str, str] | None = None,
) -> str:
    """Compile only the pinned analyzer, using checksum-locked tooling JARs."""
    directory = TOOLS / "autooas"
    source = install_source_archive("autooas/source", entry, download_cache)
    for source_patch in entry["patches"]:
        patch_source(source, source_patch)
    library = directory / "lib"
    library.mkdir(exist_ok=True)
    entries = entry["jars"]
    names = {e["name"] for e in entries}
    for cached in library.iterdir():
        if cached.name not in names:
            cached.unlink()
    jars = []
    for dependency in entries:
        destination = library / dependency["name"]
        if (
            not destination.is_file()
            or hashlib.sha256(destination.read_bytes()).hexdigest() != dependency["sha256"]
        ):
            destination.write_bytes(download(dependency, download_cache))
        jars.append(destination)
    classes = directory / "classes"
    key = build_cache.build_key(
        "autooas",
        {
            **(context or {}),
            "source": entry["sha256"],
            "patches": json.dumps(entry["patches"], sort_keys=True),
        },
    )
    if build_cache.restore(compiled_cache, key, classes):
        return source_tool_identity(directory)
    if classes.exists():
        shutil.rmtree(classes)
    classes.mkdir()
    processors = [p for p in jars if p.name.startswith("lombok-")]
    if len(processors) != 1:
        raise ValueError("AutoOAS requires one pinned analyzer annotation processor")
    subprocess.run(
        [
            str(java.with_name("javac")),
            "--release",
            "21",
            "-cp",
            os.pathsep.join(str(p) for p in jars),
            "-processorpath",
            str(processors[0]),
            "-processor",
            "lombok.launch.AnnotationProcessorHider$AnnotationProcessor",
            "-d",
            str(classes),
            *(str(p) for p in sorted((source / "src/main/java").rglob("*.java"))),
        ],
        check=True,
    )
    resources = source / "src/main/resources"
    if resources.is_dir():
        shutil.copytree(resources, classes, dirs_exist_ok=True)
    build_cache.store(compiled_cache, key, classes)
    return source_tool_identity(directory)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("runtime",), default="runtime")
    parser.add_argument(
        "--download-cache", type=Path, default=os.environ.get("MAZE_DOWNLOAD_CACHE") or None
    )
    parser.add_argument(
        "--build-cache", type=Path, default=os.environ.get("MAZE_BUILD_CACHE") or None
    )
    args = parser.parse_args()
    lock = json.loads((ROOT / "toolchain.lock.json").read_text())
    architecture = {"aarch64": "arm64", "AMD64": "x86_64"}.get(
        platform.machine(), platform.machine()
    )
    key = platform.system() + "-" + architecture
    if any(key not in lock[name]["platforms"] for name in ("oasdiff", "buf")):
        parser.error(
            "Unsupported platform. The pinned Buf and oasdiff binaries require macOS or Linux on arm64 or x86_64."
        )
    (TOOLS / "bin").mkdir(parents=True, exist_ok=True)
    (TOOLS / "lib").mkdir(exist_ok=True)
    for name in ("oasdiff", "buf"):
        entry = lock[name]["platforms"][key]
        data = download(entry, args.download_cache)
        if name == "oasdiff":
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
                matches = [
                    m for m in archive.getmembers() if Path(m.name).name == name and m.isfile()
                ]
                if len(matches) != 1:
                    raise ValueError("Unexpected analyzer archive")
                stream = archive.extractfile(matches[0])
                if stream is None:
                    raise ValueError("Missing analyzer archive entry")
                data = stream.read()
        destination = TOOLS / "bin" / name
        destination.write_bytes(data)
        destination.chmod(0o755)
    for entry in lock["javaparser"]["jars"]:
        destination = TOOLS / "lib" / entry["name"]
        if (
            not destination.exists()
            or hashlib.sha256(destination.read_bytes()).hexdigest() != entry["sha256"]
        ):
            destination.write_bytes(download(entry, args.download_cache))
    java = jdk()
    version = subprocess.run([str(java), "-version"], capture_output=True, check=True)
    context = {
        "jdk": hashlib.sha256(version.stdout + version.stderr).hexdigest(),
        "lock": hashlib.sha256((ROOT / "toolchain.lock.json").read_bytes()).hexdigest(),
        "profile": args.profile,
        "platform": platform.system() + "-" + architecture,
        "installer": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "cache_format": hashlib.sha256(Path(build_cache.__file__).read_bytes()).hexdigest(),
    }
    identities = {
        name: hashlib.sha256((TOOLS / "bin" / name).read_bytes()).hexdigest()
        for name in ("oasdiff", "buf")
    }
    installation = {
        "java": str(java),
        "lock": hashlib.sha256((ROOT / "toolchain.lock.json").read_bytes()).hexdigest(),
        "identities": identities,
    }
    for helper in JAVA_HELPERS:
        classes = helper.classes(TOOLS)
        source = helper.source_fingerprint(ROOT)
        key = build_cache.build_key(helper.name, {**context, "source": source})
        if not build_cache.restore(args.build_cache, key, classes):
            if classes.exists():
                shutil.rmtree(classes)
            classes.mkdir(parents=True)
            subprocess.run(
                [
                    str(java.with_name("javac")),
                    "--release",
                    "17",
                    "-proc:none",
                    "-Xlint:unchecked,deprecation",
                    "-Werror",
                    "-cp",
                    os.pathsep.join(
                        str(TOOLS / "lib" / e["name"]) for e in lock[helper.name]["jars"]
                    ),
                    "-d",
                    str(classes),
                    *(str(path) for path in helper.sources(ROOT)),
                ],
                check=True,
            )
            build_cache.store(args.build_cache, key, classes)
        installation[helper.source_key] = source
        identities[helper.identity_key] = helper.class_fingerprint(TOOLS)
    for name in ("code2dfd",):
        destination = install_source_archive(name, lock[name], args.download_cache)
        for source_patch in lock[name]["patches"]:
            patch_source(destination, source_patch)
        subprocess.run(
            ["uv", "sync", "--locked", "--no-dev", "--directory", str(destination)],
            check=True,
            env={key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"},
        )
        identities[name] = source_tool_identity(destination)
    identities["autooas"] = install_autooas(
        lock["autooas"], java, args.download_cache, args.build_cache, context
    )
    (TOOLS / "installation.json").write_text(json.dumps(installation, indent=2) + "\n")
    names = ("oasdiff", "buf", "javaparser", "autooas", "code2dfd")
    print("Installed " + ", ".join(f"{name} {lock[name]['version']}" for name in names))


if __name__ == "__main__":
    main()
