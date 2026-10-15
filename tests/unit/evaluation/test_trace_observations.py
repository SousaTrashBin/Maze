"""Observed topology must keep trace identities separate and missing services unknown."""

import json
import tempfile
import unittest
from pathlib import Path

from orchestrator.evaluation.runtime.traces import read_traces


class TraceTests(unittest.TestCase):
    def test_parent_links_cross_services_only_within_same_trace(self):
        def resource(service, spans):
            attributes = (
                [{"key": "service.name", "value": {"stringValue": service}}] if service else []
            )
            return {"resource": {"attributes": attributes}, "scopeSpans": [{"spans": spans}]}

        record = {
            "resourceSpans": [
                resource("orders", [{"traceId": "a", "spanId": "parent"}]),
                resource(
                    "payments",
                    [
                        {"traceId": "a", "spanId": "child", "parentSpanId": "parent"},
                        {"traceId": "b", "spanId": "unrelated", "parentSpanId": "parent"},
                    ],
                ),
                resource(None, [{"traceId": "a", "spanId": "unknown", "parentSpanId": "child"}]),
            ]
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "traces.jsonl"
            path.write_text(json.dumps(record) + "\n")
            observed = read_traces(path)
        self.assertEqual(observed.edges, (("orders", "payments"),))
        self.assertEqual(observed.traces, 2)
        self.assertEqual(observed.unattributed_spans, 1)

    def test_non_otlp_input_cannot_be_counted_as_empty_trace_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "traces.jsonl"
            path.write_text('{"unexpected": []}\n')
            with self.assertRaises(ValueError):
                read_traces(path)
