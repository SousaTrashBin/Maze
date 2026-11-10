"""Fixed size boundaries and incomplete populations retain review-only semantics."""

import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.core.discovery.service_size import ServiceSize
from orchestrator.logical_analysis.infrastructure.service_size import ServiceSizeValidator
from tests.support.models import application_model


class ServiceSizeTests(unittest.IsolatedAsyncioTestCase):
    async def test_exact_thresholds_zero_and_incomplete_population(self):
        for rows, mega, nano in (
            ((39, 39, 22), 0, 0),
            ((40, 39, 21), 1, 0),
            ((90, 9, 1), 1, 1),
            ((0, 0), 0, 0),
            ((None, 100, 1), 0, 0),
            ((100,), 0, 0),
        ):
            with self.subTest(rows=rows):
                facts = tuple(
                    ServiceSize(
                        f"s{i}",
                        f"s{i}",
                        value,
                        (1 if value == 1 else 10) if value is not None else None,
                        (),
                    )
                    for i, value in enumerate(rows)
                )
                with patch.object(Path, "open", side_effect=AssertionError("model-only")):
                    report = await ServiceSizeValidator().validate(
                        application_model(service_sizes=facts)
                    )
                self.assertEqual(
                    sum("mega-service smell candidate" in f.issue for f in report.violations), mega
                )
                self.assertEqual(
                    sum("nano-service smell candidate" in f.issue for f in report.violations), nano
                )
                if report.violations:
                    text = str(report.to_dict())
                    self.assertIn("population", text)
                    self.assertIn("39%", text)
                    self.assertIn("MARS-inspired", text)
                if None in rows or len(rows) < 2:
                    self.assertTrue(report.coverage or report.skipped_reason)

    async def test_nano_requires_both_strict_thresholds(self):
        for small_lines, small_files, expected in ((10, 1, False), (9, 2, False), (9, 1, True)):
            with self.subTest(lines=small_lines, files=small_files):
                # Total lines 60 => nano threshold 10; total files 12 => threshold 2.
                facts = (
                    ServiceSize("small", "small", small_lines, small_files, ()),
                    ServiceSize("other", "other", 20, 5, ()),
                    ServiceSize("large", "large", 40 - small_lines, 7 - small_files, ()),
                )
                report = await ServiceSizeValidator().validate(
                    application_model(service_sizes=facts)
                )
                self.assertEqual(
                    any(
                        "nano-service smell candidate: small" in f.issue for f in report.violations
                    ),
                    expected,
                )
