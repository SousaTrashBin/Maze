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
import urllib.request
from pathlib import Path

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
            if probe.returncode == 0 and compiler.returncode == 0 and match and int(match[1]) >= 17:
                return executable.resolve()
    raise RuntimeError("Install JDK 17+ or set JAVA_HOME to build the MAZE analyzer helper")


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
    for entry in lock["javaparser"]["jars"]:
        destination = TOOLS / "lib" / entry["name"]
        if (
            not destination.exists()
            or hashlib.sha256(destination.read_bytes()).hexdigest() != entry["sha256"]
        ):
            destination.write_bytes(download(entry))
    java = jdk()
    classes = TOOLS / "classes"
    classes.mkdir(exist_ok=True)
    subprocess.run(
        [
            str(java.with_name("javac")),
            "--release",
            "17",
            "-cp",
            os.pathsep.join(
                str(TOOLS / "lib" / entry["name"]) for entry in lock["javaparser"]["jars"]
            ),
            "-d",
            str(classes),
            str(ROOT / "tools/java/MazeJavaFacts.java"),
        ],
        check=True,
    )
    identities = {
        name: hashlib.sha256((TOOLS / "bin" / name).read_bytes()).hexdigest()
        for name in ("oasdiff", "buf")
    }
    identities["java_helper"] = hashlib.sha256(
        (classes / "MazeJavaFacts.class").read_bytes()
    ).hexdigest()
    (TOOLS / "installation.json").write_text(
        json.dumps(
            {
                "java": str(java),
                "lock": hashlib.sha256((ROOT / "toolchain.lock.json").read_bytes()).hexdigest(),
                "helper_source": hashlib.sha256(
                    (ROOT / "tools/java/MazeJavaFacts.java").read_bytes()
                ).hexdigest(),
                "identities": identities,
            },
            indent=2,
        )
        + "\n"
    )
    print(
        "Installed oasdiff "
        + lock["oasdiff"]["version"]
        + ", Buf "
        + lock["buf"]["version"]
        + ", JavaParser "
        + lock["javaparser"]["version"]
    )


if __name__ == "__main__":
    main()
