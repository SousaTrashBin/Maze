"""Local source and process observations for dynamic evaluation only."""

import hashlib
import os
import re
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from orchestrator.core.source import SNAPSHOT_IGNORED, source_identity


class VerificationStatus(StrEnum):
    VERIFIED = "verified"
    MISMATCH = "mismatch"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class Verification:
    status: VerificationStatus
    reason: str | None = None

    @classmethod
    def from_dict(cls, value: object) -> "Verification":
        if not isinstance(value, dict) or set(value) != {"status", "reason"}:
            raise ValueError("Runtime verification record is missing or malformed")
        status = VerificationStatus(value["status"])
        reason = value["reason"]
        if (status is VerificationStatus.VERIFIED and reason is not None) or (
            status is not VerificationStatus.VERIFIED
            and (not isinstance(reason, str) or not reason.strip())
        ):
            raise ValueError("Runtime verification status and reason disagree")
        return cls(status, reason)


@dataclass(frozen=True, slots=True)
class CheckoutProvenance:
    status: VerificationStatus
    reason: str | None = None
    revision: str | None = None
    dirty: bool | None = None
    source_prefix: str | None = None

    @classmethod
    def from_dict(cls, value: object) -> "CheckoutProvenance":
        if not isinstance(value, dict) or set(value) != {
            "status",
            "reason",
            "revision",
            "dirty",
            "source_prefix",
        }:
            raise ValueError("Runtime checkout record is missing or malformed")
        verification = Verification.from_dict({key: value[key] for key in ("status", "reason")})
        revision, dirty, prefix = value["revision"], value["dirty"], value["source_prefix"]
        if verification.status is VerificationStatus.UNAVAILABLE:
            if any(item is not None for item in (revision, dirty, prefix)):
                raise ValueError("Unavailable runtime checkout cannot claim observed identity")
        elif (
            not isinstance(revision, str)
            or re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", revision) is None
            or type(dirty) is not bool
            or verification.status is VerificationStatus.VERIFIED
            and dirty
            or not isinstance(prefix, str)
            or not prefix
            or Path(prefix).is_absolute()
            or ".." in Path(prefix).parts
        ):
            raise ValueError("Runtime checkout identity is invalid or contradictory")
        return cls(verification.status, verification.reason, revision, dirty, prefix)


def checkout_provenance(source: Path, claim: str | None = None) -> CheckoutProvenance:
    """Observe the selected source checkout; labels and snapshots may lack Git identity."""

    def git(*arguments: str) -> str:
        return subprocess.run(
            ["git", "-C", str(source), *arguments],
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        ).stdout.strip()

    try:
        root = Path(git("rev-parse", "--show-toplevel")).resolve()
        revision = git("rev-parse", "HEAD")
        prefix = source.resolve().relative_to(root).as_posix()
        if not git("ls-files", "--cached", "--", "."):
            return CheckoutProvenance(
                VerificationStatus.UNAVAILABLE,
                "Selected source has no tracked files in the containing Git checkout.",
            )
        dirty = bool(git("status", "--porcelain", "--untracked-files=all", "--", "."))
    except (OSError, ValueError, subprocess.SubprocessError):
        return CheckoutProvenance(
            VerificationStatus.UNAVAILABLE, "Selected source has no verifiable Git checkout."
        )
    reason = (
        "Selected source has uncommitted changes."
        if dirty
        else "Claimed revision differs from the selected source checkout."
        if claim is not None and claim != revision
        else None
    )
    return CheckoutProvenance(
        VerificationStatus.MISMATCH if reason else VerificationStatus.VERIFIED,
        reason,
        revision,
        dirty,
        prefix,
    )


@dataclass(frozen=True, slots=True)
class InputSnapshot:
    fingerprint: str
    files: tuple[tuple[str, str], ...]

    @classmethod
    def capture(cls, source: Path) -> "InputSnapshot":
        identity = source_identity(source)
        files = []
        for path in sorted(source.rglob("*")):
            relative = path.relative_to(source)
            if not any(part in SNAPSHOT_IGNORED for part in relative.parts) and path.is_file():
                files.append((relative.as_posix(), hashlib.sha256(path.read_bytes()).hexdigest()))
        if source_identity(source) != identity:
            raise ValueError("Source inputs changed while taking the snapshot")
        return cls(identity, tuple(files))

    def verify(self, directory: Path, *, allow_outputs: bool = False) -> None:
        """Check original inputs while allowing compilation to add generated output."""
        if not allow_outputs and source_identity(directory) != self.fingerprint:
            raise ValueError("Source inputs changed after materialization")
        if allow_outputs:
            known = {name for name, _ in self.files}
            for path in directory.rglob("*"):
                relative = path.relative_to(directory)
                if (
                    path.is_file()
                    and relative.as_posix() not in known
                    and "target" not in relative.parts
                ):
                    raise ValueError(f"Unrecorded source/build input: {relative.as_posix()}")
        for name, digest in self.files:
            path = directory / name
            if (
                path.is_symlink()
                or not path.is_file()
                or hashlib.sha256(path.read_bytes()).hexdigest() != digest
            ):
                raise ValueError(f"Source/build input changed: {name}")


@dataclass(frozen=True, slots=True)
class ListenerProvenance:
    status: VerificationStatus
    reason: str | None = None
    pids: tuple[int, ...] = ()


def _linux_listeners(host: str, port: int) -> set[int]:
    inodes = set()
    for name, family in (("tcp", socket.AF_INET), ("tcp6", socket.AF_INET6)):
        table = Path("/proc/net") / name
        if not table.exists():
            continue
        for row in table.read_text().splitlines()[1:]:
            columns = row.split()
            address, number = columns[1].split(":")
            if columns[3] != "0A" or int(number, 16) != port:
                continue
            raw = bytes.fromhex(address)
            raw = (
                raw[::-1]
                if family == socket.AF_INET
                else b"".join(raw[index : index + 4][::-1] for index in range(0, 16, 4))
            )
            bound = socket.inet_ntop(family, raw)
            if bound in {host, "0.0.0.0", "::", f"::ffff:{host}"}:
                inodes.add(columns[9])
    if not inodes:
        return set()
    owners: dict[str, set[int]] = {inode: set() for inode in inodes}
    for process in Path("/proc").iterdir():
        if not process.name.isdecimal():
            continue
        try:
            for descriptor in (process / "fd").iterdir():
                try:
                    destination = descriptor.readlink().as_posix()
                except OSError:
                    continue
                if destination.startswith("socket:[") and destination[8:-1] in owners:
                    owners[destination[8:-1]].add(int(process.name))
        except OSError:
            continue
    if any(not pids for pids in owners.values()):
        raise OSError("Listening socket ownership is not visible in /proc")
    return set().union(*owners.values())


def listener_provenance(host: str, port: int, process_group: int) -> ListenerProvenance:
    """Independently establish which process group owns the selected TCP listener."""
    try:
        if sys.platform.startswith("linux"):
            pids = _linux_listeners(host, port)
        else:
            executable = shutil.which("lsof")
            if executable is None:
                raise OSError("No supported listener ownership observer is available")
            observed = subprocess.run(
                [executable, "-nP", "-a", f"-iTCP@{host}:{port}", "-sTCP:LISTEN", "-Fp"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if observed.returncode not in {0, 1}:
                raise OSError("lsof could not inspect the listening socket")
            pids = {int(line[1:]) for line in observed.stdout.splitlines() if line.startswith("p")}
        if not pids:
            return ListenerProvenance(
                VerificationStatus.MISMATCH, "No owned listening socket was found."
            )
        if any(os.getpgid(pid) != process_group for pid in pids):
            return ListenerProvenance(
                VerificationStatus.MISMATCH,
                "Listener belongs to another process group.",
                tuple(sorted(pids)),
            )
        return ListenerProvenance(VerificationStatus.VERIFIED, pids=tuple(sorted(pids)))
    except (OSError, ValueError, IndexError, subprocess.SubprocessError) as exc:
        return ListenerProvenance(VerificationStatus.UNAVAILABLE, str(exc))
