import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from scripts import tcia_dicom_reconciliation as reconciliation
from scripts import tcia_nbia_public_inventory as nbia


def row(uid="1.2.3", **fields):
    return {
        "SeriesInstanceUID": uid, "StudyInstanceUID": "1.2", "PatientID": "case",
        "Collection": "Example", "Modality": "RTSTRUCT", "ThirdPartyAnalysis": "yes",
        "ImageCount": 1, "Authorized": 1, "ReleasedStatus": "Yes",
        "DataDescriptionURI": "https://doi.org/10.7937/example",
        "LicenseURI": "https://creativecommons.org/licenses/by/4.0/",
        **fields,
    }


class ReconciliationTests(unittest.TestCase):
    def test_checksum_reuse_expires_and_empty_checksum_forces_live_read(self):
        calls = []
        digest = "a" * 32

        def fetch(endpoint, values, *, post=False):
            calls.append(endpoint)
            if post:
                return digest.encode()
            return json.dumps([row()]).encode()

        with tempfile.TemporaryDirectory() as directory:
            self.assertFalse(nbia.load_collection("Example", directory, fetch=fetch, now=10)[1])
            self.assertTrue(nbia.load_collection("Example", directory, fetch=fetch, now=11)[1])
            self.assertEqual(calls.count("getSeries"), 1)
            self.assertFalse(nbia.load_collection("Example", directory, fetch=fetch, now=10 + nbia.MAX_AGE)[1])
            digest = ""
            self.assertFalse(nbia.load_collection("Example", directory, fetch=fetch, now=12 + nbia.MAX_AGE)[1])
            self.assertEqual(calls.count("getSeries"), 3)

    def test_reuse_rechecks_access_and_conservatively_adds_only_nbia_difference(self):
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory) / "snapshot.sqlite"
            with sqlite3.connect(snapshot) as db:
                db.executescript("""
                    CREATE TABLE agent_current_downloads (
                        dataset_type, short_title, download_url, license_url,
                        license_label, access_level, series, hidden, controlled_access, download_method
                    );
                    CREATE TABLE agent_dataset_access_summary (
                        dataset_type, short_title, doi, current_version_number
                    );
                    INSERT INTO agent_current_downloads VALUES (
                      'Analysis Result','Example-Annotations','selection.tcia',
                      'https://creativecommons.org/licenses/by/4.0/','CC BY 4.0','open',1,0,0,'dicom_manifest'
                    );
                    INSERT INTO agent_dataset_access_summary VALUES (
                      'Analysis Result','Example-Annotations','10.7937/example','2'
                    );
                """)
            rows = [row(), row("1.2.4"), row("1.2.5")]
            queries = []

            def recheck(uids):
                queries.extend(uids)
                return [row("1.2.4"), row("1.2.5", Authorized=0)]

            routed, modes = reconciliation.reconcile(
                snapshot, pd.DataFrame({"SeriesInstanceUID": ["1.2.3", "1.2.6"]}),
                "test", Path(directory), observe=lambda _: [("Example", rows, True)],
                verify=recheck,
            )
            self.assertEqual(queries, ["1.2.4", "1.2.5"])
            self.assertEqual([route[0] for route in routed], ["1.2.4"])
            self.assertEqual(modes, {("Analysis Result", "Example-Annotations"): 2})

    def test_previous_edition_keeps_exact_scope_when_nbia_omits_the_license(self):
        scope = ("Collection", "Example")
        manifest = b"ListOfSeriesToDownload=\n1.2.3\n"
        url = "https://www.cancerimagingarchive.net/current.tcia"
        pin = {
            "manifest_url": url, "manifest_sha256": hashlib.sha256(manifest).hexdigest(),
            "license_label": "CC BY 4.0",
        }
        download = dict(pin, doi="10.7937/example", access_level="open",
                        license_url="https://creativecommons.org/licenses/by/4.0/",
                        current_version_number="2", download_url=url)
        observe = lambda _: [("Example", [
            row(ThirdPartyAnalysis="no", LicenseURI=None),
            row("1.2.4", ThirdPartyAnalysis="no"),
        ], False)]
        with (
            patch.object(reconciliation, "load_release_scopes", return_value={download["doi"]: {scope: [download]}}),
            patch.object(reconciliation, "prior_editions", return_value={download["doi"]: {"1.2.3": pin}}),
        ):
            args = (None, pd.DataFrame({"SeriesInstanceUID": ["1.2.9"]}), "test", None)
            routes, modes = reconciliation.reconcile(*args, observe=observe, fetch_manifest=lambda _: manifest)
            self.assertEqual(modes, {scope: 1})
            self.assertEqual([record[0] for record in routes], ["1.2.3"])
            with self.assertRaisesRegex(ValueError, "manifest changed"):
                reconciliation.reconcile(*args, observe=observe, fetch_manifest=lambda _: b"changed")


if __name__ == "__main__":
    unittest.main()
