import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import tcia_source_preflight as preflight


class SourcePreflightTests(unittest.TestCase):
    def test_expected_prefixes_reject_html(self):
        for source, sample in {
            "wordpress": b'{"results": [',
            "pathdb": b'"collection","slide_id","patient_id"\r\n',
            "endnote": b'<?xml version="1.0"?><xml><records><record>',
            "dicom_manifest": b'\xef\xbb\xbfmanifestVersion=3.0\r\nListOfSeriesToDownload=\r\n1.2.3',
        }.items():
            with self.subTest(source=source):
                self.assertTrue(preflight.expected_prefix(source, sample))
                self.assertFalse(preflight.expected_prefix(source, b'<html>Unavailable</html>'))

    @patch.object(preflight.time, "sleep")
    def test_timeout_retry_then_success_reads_only_the_prefix(self, sleep):
        opener = MagicMock()
        response = opener.open.return_value.__enter__.return_value
        response.status = 206
        response.read.return_value = b'ListOfSeriesToDownload=\n1.2.3'
        opener.open.side_effect = [URLError(TimeoutError("private URL")), opener.open.return_value]
        result = preflight.probe("dicom_manifest", "https://cancerimagingarchive.net/example.tcia", opener)
        self.assertEqual(result, {
            "source": "dicom_manifest", "status": "ok", "attempts": 2, "http_status": 206,
        })
        self.assertEqual(opener.open.call_count, 2)
        response.read.assert_called_once_with(preflight.SAMPLE_BYTES)
        sleep.assert_called_once_with(15)

    @patch.object(preflight.time, "sleep")
    def test_service_outage_exhausts_backoff(self, sleep):
        opener = MagicMock()
        url = "https://cancerimagingarchive.net/"
        opener.open.side_effect = HTTPError(url, 503, "busy", {}, None)
        result = preflight.probe("wordpress", url, opener)
        self.assertEqual(result["attempts"], 4)
        self.assertEqual(result["http_status"], 503)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [15, 45, 90])

    @patch.object(preflight, "manifest_sample", return_value="https://cancerimagingarchive.net/old.tcia")
    @patch.object(preflight, "probe")
    def test_retired_manifest_is_advisory(self, probe, sample):
        probe.side_effect = lambda source, *_: {
            "source": source, "status": "http_error" if source == "dicom_manifest" else "ok",
            "attempts": 1, "http_status": 404 if source == "dicom_manifest" else 200,
        }
        with tempfile.TemporaryDirectory() as directory:
            args = ["preflight", "--previous-snapshot", "prior", "--out", directory + "/report.json"]
            with patch.object(sys, "argv", args), contextlib.redirect_stdout(io.StringIO()) as output:
                preflight.main()
            self.assertIn("::warning title=TCIA source preflight::dicom_manifest", output.getvalue())

    def test_workflow_blocks_before_build_and_keeps_diagnostics(self):
        workflow = (SCRIPTS.parent / ".github/workflows/update-snapshot.yml").read_text()
        before, after = workflow.split("- name: Build snapshot")
        step = before.split("- name: Probe public TCIA sources")[1]
        self.assertIn("python scripts/tcia_source_preflight.py", step)
        self.assertNotIn("continue-on-error", step)
        diagnostics, release = after.split("- name: Upload validated V2 source inputs")
        self.assertIn("dist/tcia_source_preflight.json", diagnostics)
        self.assertNotIn("dist/tcia_source_preflight.json", release)

    def test_permanent_http_failure_is_redacted_and_not_retried(self):
        opener = MagicMock()
        url = "https://cancerimagingarchive.net/example.tcia"
        opener.open.side_effect = HTTPError(url + "?sensitive", 403, "sensitive", {}, None)
        result = preflight.probe("dicom_manifest", url, opener)
        self.assertEqual(result, {
            "source": "dicom_manifest", "status": "http_error", "attempts": 1, "http_status": 403,
        })
        opener.open.assert_called_once()

    def test_external_or_credential_bearing_redirect_is_rejected(self):
        handler = preflight.PublicSourceRedirects()
        for url in ("http://cancerimagingarchive.net/file", "https://example.com/file",
                    "https://user:secret@cancerimagingarchive.net/file"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                handler.redirect_request(None, None, 302, "", {}, url)

    @patch.object(preflight, "probe")
    def test_missing_prior_snapshot_still_reports_other_probes(self, probe):
        probe.side_effect = lambda source, *_: {
            "source": source, "status": "timeout", "attempts": 2, "http_status": None,
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            out = root / "dist" / "preflight.json"
            output = io.StringIO()
            args = ["preflight", "--previous-snapshot", str(root / "missing.sqlite"), "--out", str(out)]
            with patch.object(sys, "argv", args), contextlib.redirect_stdout(output), self.assertRaises(SystemExit):
                preflight.main()
            statuses = {item["source"]: item["status"] for item in json.loads(out.read_text())["probes"]}
            self.assertEqual(statuses, {"wordpress": "timeout", "pathdb": "timeout",
                                        "endnote": "timeout", "dicom_manifest": "no_previous_sample"})
            self.assertIn("::error title=TCIA source preflight::wordpress", output.getvalue())


if __name__ == "__main__":
    unittest.main()
