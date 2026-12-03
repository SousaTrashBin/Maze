"""Sample Docker resource counters alongside a workload; no energy conversion or body capture."""

from __future__ import annotations

import argparse
import http.client
import json
import os
import signal
import socket
import statistics
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlencode


def counters(stats: dict) -> dict:
    io = stats.get("blkio_stats", {})

    def total(field: str, operation: str):
        rows = io.get(field)
        return sum(row["value"] for row in rows if row["op"].lower() == operation) if rows else None

    networks = stats.get("networks")
    return {
        "cpu_nanoseconds": stats.get("cpu_stats", {}).get("cpu_usage", {}).get("total_usage"),
        "memory_usage_bytes": stats.get("memory_stats", {}).get("usage"),
        "read_bytes": total("io_service_bytes_recursive", "read"),
        "write_bytes": total("io_service_bytes_recursive", "write"),
        "read_operations": total("io_serviced_recursive", "read"),
        "write_operations": total("io_serviced_recursive", "write"),
        "network_rx_bytes": sum(n["rx_bytes"] for n in networks.values()) if networks else None,
        "network_tx_bytes": sum(n["tx_bytes"] for n in networks.values()) if networks else None,
    }


def io_counters(text: str) -> dict[str, int]:
    fields = {
        "rbytes": "read_bytes",
        "wbytes": "write_bytes",
        "rios": "read_operations",
        "wios": "write_operations",
    }
    totals = dict.fromkeys(fields.values(), 0)
    for line in text.splitlines():
        values = dict(item.split("=", 1) for item in line.split()[1:])
        if not fields.keys() <= values.keys():
            raise ValueError("Incomplete cgroup io.stat counters")
        for field, name in fields.items():
            value = int(values[field])
            if value < 0:
                raise ValueError("Negative cgroup io.stat counter")
            totals[name] += value
    return totals


def summarize(samples: list[dict]) -> dict:
    if len(samples) < 2 or not samples[0]["containers"]:
        raise ValueError("At least two nonempty resource samples are required")
    first = samples[0]["containers"]
    services, gaps = {}, []
    for sample in samples:
        if sample["containers"].keys() != first.keys():
            raise ValueError("Container inventory changed during resource sampling")
    for name, start in first.items():
        rows = [sample["containers"][name] for sample in samples]
        if any(row["id"] != start["id"] for row in rows):
            raise ValueError(f"{name}: container identity changed")
        memory = [row["memory_usage_bytes"] for row in rows]
        complete = all(value is not None for value in memory)
        result = {
            "container": start["id"],
            "samples": len(rows),
            "memory_median_bytes": statistics.median(memory) if complete else None,
            "memory_sampled_peak_bytes": max(memory) if complete else None,
        }
        if not complete:
            gaps.append(f"{name}: memory usage unavailable")
        for key in start.keys() - {"id", "memory_usage_bytes"}:
            values = [row[key] for row in rows]
            if any(value is None for value in values):
                result[key] = None
                gaps.append(f"{name}: {key} unavailable")
            elif any(b < a for a, b in zip(values, values[1:])):
                raise ValueError(f"{name}: {key} counter decreased (restart or reset)")
            else:
                result[key] = values[-1] - values[0]
        services[name] = result
    return {
        "scope": "Docker container counters; memory includes cache; network includes headers and all container traffic",
        "window_seconds": samples[-1]["seconds"] - samples[0]["seconds"],
        "services": services,
        "gaps": gaps,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    endpoint = os.environ.get("DOCKER_HOST")
    if not endpoint or os.environ.get("DOCKER_CONTEXT"):
        context = json.loads(subprocess.check_output(["docker", "context", "inspect"]))[0]
        endpoint = context["Endpoints"]["docker"]["Host"]
    if not endpoint.startswith("unix://"):
        raise ValueError("Resource sampling requires a local Unix Docker socket")

    def get(path):
        connection = http.client.HTTPConnection("localhost", timeout=10)
        connection.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.sock.settimeout(10)
        try:
            connection.sock.connect(endpoint.removeprefix("unix://"))
            connection.request("GET", path)
            response = connection.getresponse()
            if response.status != 200:
                raise ValueError(f"Docker resource API {path}: HTTP {response.status}")
            return json.load(response)
        finally:
            connection.close()

    version = get("/version")["ApiVersion"]
    filters = urlencode(
        {"filters": json.dumps({"label": [f"com.docker.compose.project={args.project}"]})}
    )
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    samples, started = [], time.monotonic()
    with args.output.open("x") as stream:
        while True:
            final = stop.is_set()
            containers = {}
            for container in get(f"/v{version}/containers/json?{filters}"):
                name = container["Labels"]["com.docker.compose.service"]
                if name in containers:
                    raise ValueError(f"{name}: multiple containers per service are not supported")
                identity = container["Id"]
                raw = get(f"/v{version}/containers/{identity}/stats?stream=false&one-shot=true")
                row = {"id": identity, **counters(raw)}
                # The Docker API may omit IO operations; read native cgroup v2 when accessible.
                info = get(f"/v{version}/containers/{identity}/json")
                if (
                    not info["State"]["Running"]
                    or info["State"]["OOMKilled"]
                    or info["RestartCount"]
                ):
                    raise ValueError(f"{name}: stopped, restarted or OOM-killed container")
                group_file = Path(f"/proc/{info['State']['Pid']}/cgroup")
                if group_file.is_file():
                    groups = [
                        line.split(":", 2)[2]
                        for line in group_file.read_text().splitlines()
                        if line.startswith("0::")
                    ]
                    if groups and identity in groups[0]:
                        io_file = Path("/sys/fs/cgroup") / groups[0].lstrip("/") / "io.stat"
                        if io_file.is_file():
                            row.update(io_counters(io_file.read_text()))
                containers[name] = row
            sample = {"seconds": time.monotonic() - started, "containers": containers}
            stream.write(json.dumps(sample) + "\n")
            stream.flush()
            samples.append(sample)
            if len(samples) == 1:
                args.output.with_suffix(".ready").touch()
            if final:
                break
            stop.wait(5)
    args.output.with_suffix(".summary.json").write_text(
        json.dumps(summarize(samples), indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
