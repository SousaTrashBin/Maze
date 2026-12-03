import hashlib
import http.client
import unittest
from unittest.mock import MagicMock, patch

from scripts import setup_tools


class DownloadRetryTests(unittest.TestCase):
    entry = {"url": "https://example.invalid/tool", "sha256": hashlib.sha256(b"tool").hexdigest()}

    def download(self, *reads):
        response = MagicMock()
        response.__enter__.return_value.read.side_effect = reads
        with (
            patch("urllib.request.urlopen", return_value=response) as urlopen,
            patch("time.sleep"),
            patch("builtins.print"),
        ):
            try:
                return setup_tools.download(self.entry)
            finally:
                self.calls = urlopen.call_count

    def test_interrupted_reads_are_retried(self):
        self.assertEqual(
            self.download(TimeoutError(), http.client.IncompleteRead(b"t"), b"tool"), b"tool"
        )
        self.assertEqual(self.calls, 3)

    def test_last_failure_is_raised(self):
        with self.assertRaises(TimeoutError):
            self.download(TimeoutError(), TimeoutError(), TimeoutError())
        self.assertEqual(self.calls, 3)

    def test_checksum_mismatch_is_not_retried(self):
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            self.download(b"wrong")
        self.assertEqual(self.calls, 1)

    def test_platform_validation_precedes_downloads(self):
        from contextlib import redirect_stderr
        from io import StringIO

        with (
            patch("sys.argv", ["setup_tools"]),
            patch("scripts.setup_tools.platform.system", return_value="Unsupported"),
            patch("scripts.setup_tools.download") as download,
            redirect_stderr(StringIO()) as errors,
            self.assertRaises(SystemExit) as result,
        ):
            setup_tools.main()
        self.assertEqual(result.exception.code, 2)
        self.assertIn("require macOS or Linux on arm64 or x86_64", errors.getvalue())
        download.assert_not_called()
