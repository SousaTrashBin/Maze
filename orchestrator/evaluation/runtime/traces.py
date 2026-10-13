"""Offline OpenTelemetry trace observations; missing spans do not prove absent calls."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class TraceObservations:
    edges: tuple[tuple[str, str], ...]
    traces: int
    spans: int
    unattributed_spans: int


def read_traces(path: Path) -> TraceObservations:
    spans: dict[tuple[str, str], tuple[str | None, str]] = {}
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        record: Any = json.loads(line)
        if not isinstance(record, dict) or not isinstance(record.get("resourceSpans"), list):
            raise ValueError("Expected OpenTelemetry OTLP JSON resourceSpans records")
        for resource in record["resourceSpans"]:
            attributes = resource.get("resource", {}).get("attributes", [])
            names = [
                a.get("value", {}).get("stringValue")
                for a in attributes
                if a.get("key") == "service.name"
            ]
            service = (
                names[0] if len(names) == 1 and isinstance(names[0], str) and names[0] else None
            )
            for scope in resource.get("scopeSpans", []):
                for span in scope.get("spans", []):
                    trace, identity = span.get("traceId"), span.get("spanId")
                    parent = span.get("parentSpanId", "")
                    if (
                        not isinstance(trace, str)
                        or not trace
                        or not isinstance(identity, str)
                        or not identity
                        or not isinstance(parent, str)
                    ):
                        raise ValueError("Trace/span identity is missing or invalid")
                    key = trace, identity
                    value = service, parent
                    if key in spans and spans[key] != value:
                        raise ValueError("Conflicting duplicate trace/span identity")
                    spans[key] = value
    edges = set()
    for (trace, _), (service, parent) in spans.items():
        previous = spans.get((trace, parent))
        if (
            service is not None
            and previous is not None
            and previous[0] is not None
            and previous[0] != service
        ):
            edges.add((previous[0], service))
    return TraceObservations(
        tuple(sorted(edges)),
        len({trace for trace, _ in spans}),
        len(spans),
        sum(service is None for service, _ in spans.values()),
    )
