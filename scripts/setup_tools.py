"""Install checksum-pinned analyzer tools; never read or build a target application."""

import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

from orchestrator.core.tooling.java_helpers import JAVA_HELPERS
from orchestrator.core.tooling.toolchain import source_tool_identity

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / ".tools"


def download(entry: dict[str, str]) -> bytes:
    with urllib.request.urlopen(entry["url"], timeout=120) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError("Analyzer download checksum mismatch")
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


def install_source_archive(name: str, entry: dict[str, str]) -> Path:
    destination = TOOLS / name
    with tempfile.TemporaryDirectory(prefix="analyzer-install-", dir=TOOLS) as temporary:
        with tarfile.open(fileobj=io.BytesIO(download(entry)), mode="r:gz") as archive:
            archive.extractall(temporary, filter="data")
        roots = tuple(Path(temporary).iterdir())
        if len(roots) != 1 or not roots[0].is_dir():
            raise ValueError("Unexpected analyzer source archive")
        if destination.exists():
            shutil.rmtree(destination)
        shutil.copytree(roots[0], destination)
    return destination


def install_autooas(entry: dict[str, Any], java: Path) -> str:
    """Compile only the pinned analyzer, using checksum-locked tooling JARs."""
    directory = TOOLS / "autooas"
    source = install_source_archive("autooas/source", entry)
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
            destination.write_bytes(download(dependency))
        jars.append(destination)
    classes = directory / "classes"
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
    return source_tool_identity(directory)


def main() -> None:
    lock = json.loads((ROOT / "toolchain.lock.json").read_text())
    architecture = {"aarch64": "arm64", "AMD64": "x86_64"}.get(
        platform.machine(), platform.machine()
    )
    key = platform.system() + "-" + architecture
    (TOOLS / "bin").mkdir(parents=True, exist_ok=True)
    (TOOLS / "lib").mkdir(exist_ok=True)
    for name in ("oasdiff", "buf"):
        entry = lock[name]["platforms"][key]
        data = download(entry)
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
    for entry in [
        *lock["javaparser"]["jars"],
        *lock["smallrye"]["jars"],
        *lock["smallrye"]["fixture_jars"],
    ]:
        destination = TOOLS / "lib" / entry["name"]
        if (
            not destination.exists()
            or hashlib.sha256(destination.read_bytes()).hexdigest() != entry["sha256"]
        ):
            destination.write_bytes(download(entry))
    java = jdk()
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
        # Rebuild only this helper's isolated classpath; removed classes cannot linger.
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
                os.pathsep.join(str(TOOLS / "lib" / e["name"]) for e in lock[helper.name]["jars"]),
                "-d",
                str(classes),
                *(str(path) for path in helper.sources(ROOT)),
            ],
            check=True,
        )
        installation[helper.source_key] = helper.source_fingerprint(ROOT)
        identities[helper.identity_key] = helper.class_fingerprint(TOOLS)
    engine = lock["code2dfd"]
    for name in ("code2dfd", "microfreshener"):
        destination = install_source_archive(name, lock[name])
        subprocess.run(
            ["uv", "sync", "--locked", "--directory", str(destination)],
            check=True,
            env={key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"},
        )
        identities[name] = source_tool_identity(destination)
    identities["autooas"] = install_autooas(lock["autooas"], java)
    (TOOLS / "installation.json").write_text(json.dumps(installation, indent=2) + "\n")
    print(
        "Installed oasdiff "
        + lock["oasdiff"]["version"]
        + ", Buf "
        + lock["buf"]["version"]
        + ", JavaParser "
        + lock["javaparser"]["version"]
        + ", SmallRye OpenAPI "
        + lock["smallrye"]["version"]
        + ", Code2DFD "
        + engine["version"]
        + ", AutoOAS "
        + lock["autooas"]["version"]
        + ", microFreshener "
        + lock["microfreshener"]["version"]
    )


if __name__ == "__main__":
    main()
