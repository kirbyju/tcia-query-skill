import importlib.util
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

try:
    import pandas as pd
except ImportError:
    pd = None


SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


projection = load("tcia_idc_participant_projection")


class IDCParticipantProjectionTests(unittest.TestCase):
    @unittest.skipIf(pd is None, "pandas is installed with the idc-index build dependency")
    def test_current_collection_uses_manifest_uids_and_keeps_sr_in_analysis_result(self):
        manifest_url = "https://www.cancerimagingarchive.net/current.tcia"
        doi = "10.7937/example"
        old = dict(
            collection_id="breast_diagnosis", analysis_result_id=None,
            PatientID="breast-1", SeriesInstanceUID="1.2.1", StudyInstanceUID="1.2",
            Modality="MR", instanceCount=4, source_DOI=doi,
        )
        sr = dict(old, analysis_result_id="dicom_sr_breast_clinical",
                  SeriesInstanceUID="1.2.2", Modality="SR")
        new = dict(old, SeriesInstanceUID="1.2.3")
        nbia = dict(
            Collection="Breast-Diagnosis", ThirdPartyAnalysis="NO", PatientID="breast-1", Authorized="1",
            SeriesInstanceUID="1.2.3", StudyInstanceUID="1.2", Modality="MR", ImageCount=4,
        )
        calls = []

        def fetch(url):
            calls.append(url)
            if url == manifest_url:
                return b"ListOfSeriesToDownload=\n1.2.3\n"
            raise AssertionError("Unexpected manifest URL")

        def fetch_nbia(uids):
            calls.append(uids)
            return [nbia]

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot = root / "snapshot.sqlite"
            out = root / "projection.sqlite"
            with sqlite3.connect(snapshot) as conn:
                conn.executescript("""
                    CREATE TABLE agent_datasets (dataset_type, short_title, hidden);
                    INSERT INTO agent_datasets VALUES
                        ('Collection', 'BREAST-DIAGNOSIS', 0),
                        ('Analysis Result', 'DICOM-SR-Breast-Clinical', 0);
                    CREATE TABLE agent_current_downloads (
                        dataset_type, short_title, hidden, access_level, controlled_access,
                        file_types, download_url, series, license_label
                    );
                    CREATE TABLE agent_dataset_access_summary (
                        dataset_type, short_title, doi, current_version_number
                    );
                    INSERT INTO agent_dataset_access_summary VALUES
                        ('Collection', 'BREAST-DIAGNOSIS', '10.7937/example', '2');
                """)
                conn.execute(
                    "INSERT INTO agent_current_downloads VALUES "
                    "('Collection','BREAST-DIAGNOSIS',0,'open',0,'DICOM',?,1,'CC BY 3.0')",
                    (manifest_url,),
                )
            for provider, index in (("NBIA", [old, sr]), ("IDC", [old, sr, new])):
                calls.clear()
                projection.build_database(
                    out, snapshot_db=snapshot, index_frame=pd.DataFrame(index),
                    source_version="v25@25.0.5", replace=True, fetch_current_metadata=fetch,
                    fetch_current_nbia=fetch_nbia,
                )
                self.assertEqual(len(calls), 2 if provider == "NBIA" else 1)
                with sqlite3.connect(out) as conn:
                    self.assertEqual(conn.execute(
                        "SELECT series_uid, provider FROM public_dicom_manifest_series"
                    ).fetchall(), [("1.2.3", provider)])
                    self.assertEqual(conn.execute(
                        "SELECT dataset_type, modalities, series_count "
                        "FROM agent_idc_dataset_participants ORDER BY dataset_type"
                    ).fetchall(), [("Analysis Result", "SR", 1), ("Collection", "MR", 1)])
            nbia["ThirdPartyAnalysis"] = "yes"
            with self.assertWarnsRegex(UserWarning, "could not be verified"):
                projection.build_database(
                    out, snapshot_db=snapshot, index_frame=pd.DataFrame([old, sr]),
                    replace=True, fetch_current_metadata=fetch,
                    fetch_current_nbia=fetch_nbia,
                )
            self.assertTrue(projection.validate_database(out)["ok"])
            with sqlite3.connect(out) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM public_dicom_manifest_series").fetchone()[0], 0)

    @unittest.skipIf(pd is None, "pandas is installed with the idc-index build dependency")
    def test_projects_collection_and_analysis_result_memberships(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot = root / "snapshot.sqlite"
            output = root / "idc.sqlite"
            with sqlite3.connect(snapshot) as conn:
                conn.execute(
                    "CREATE TABLE agent_datasets "
                    "(dataset_type TEXT, short_title TEXT, hidden INTEGER)"
                )
                conn.executemany(
                    "INSERT INTO agent_datasets VALUES (?,?,?)",
                    [
                        ("Collection", "Source-Collection", 0),
                        ("Analysis Result", "Tumor-Annotations", 0),
                        ("Analysis Result", "Hidden-Result", 1),
                    ],
                )
            frame = pd.DataFrame(
                [
                    {
                        "collection_id": "source_collection",
                        "analysis_result_id": "tumor_annotations",
                        "PatientID": "CASE-001",
                        "StudyInstanceUID": "study-1",
                        "SeriesInstanceUID": "series-1",
                        "Modality": "SEG",
                        "source_DOI": "10.example/idc",
                    },
                    {
                        "collection_id": "source_collection",
                        "analysis_result_id": "tumor_annotations",
                        "PatientID": "CASE-001",
                        "StudyInstanceUID": "study-1",
                        "SeriesInstanceUID": "series-2",
                        "Modality": "CT",
                        "source_DOI": "10.example/idc",
                    },
                    {
                        "collection_id": "source_collection",
                        "analysis_result_id": "hidden_result",
                        "PatientID": "CASE-002",
                        "StudyInstanceUID": "study-2",
                        "SeriesInstanceUID": "series-3",
                        "Modality": "SEG",
                        "source_DOI": "",
                    },
                ]
            )
            geometry = pd.DataFrame(
                [
                    {
                        "SeriesInstanceUID": "series-1",
                        "regularly_spaced_3d_volume": False,
                    },
                    {
                        "SeriesInstanceUID": "series-2",
                        "regularly_spaced_3d_volume": True,
                    },
                ]
            )
            result = projection.build_database(
                output,
                snapshot_db=snapshot,
                replace=True,
                index_frame=frame,
                geometry_frame=geometry,
                source_version="v-test",
            )
            self.assertEqual(
                result["counts"]["analysis_result_participant_memberships"], 1
            )
            validation = projection.validate_database(output)
            self.assertTrue(validation["ok"], validation["errors"])
            regression = projection.validate_database(
                output, minimum_analysis_result_memberships=2
            )
            self.assertFalse(regression["ok"])
            self.assertIn("analysis_result_participants coverage regression", regression["errors"][0])
            with sqlite3.connect(output) as conn:
                self.assertEqual(
                    conn.execute(
                        "SELECT participant_id, study_count, series_count, modalities, "
                        "source_analysis_result_ids_json "
                        "FROM idc_dataset_participants "
                        "WHERE dataset_type='Analysis Result'"
                    ).fetchone(),
                    (
                        "CASE-001",
                        1,
                        2,
                        "CT;SEG",
                        '["tumor_annotations"]',
                    ),
                )
                self.assertEqual(
                    conn.execute(
                        "SELECT geometry_statuses, geometry_eligible_series_count, "
                        "geometry_checked_series_count, "
                        "regularly_spaced_volume_series_count, "
                        "non_regular_volume_series_count, "
                        "geometry_not_checked_series_count "
                        "FROM idc_dataset_participants "
                        "WHERE dataset_type='Analysis Result'"
                    ).fetchone(),
                    ("checked_not_regular;checked_regular", 2, 2, 1, 1, 0),
                )
                self.assertEqual(
                    conn.execute(
                        "SELECT source_dataset_id, reason FROM idc_unmatched_datasets "
                        "WHERE dataset_type='Analysis Result'"
                    ).fetchone(),
                    ("hidden_result", "not_visible_in_tcia_wordpress_snapshot"),
                )


if __name__ == "__main__":
    unittest.main()
