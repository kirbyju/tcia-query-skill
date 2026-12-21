#!/usr/bin/env python3

from __future__ import annotations

import importlib.util
import io
import json
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "tcia_clinical_metadata.py"
SPEC = importlib.util.spec_from_file_location("tcia_clinical_metadata", SCRIPT)
assert SPEC and SPEC.loader
CLINICAL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CLINICAL)


class ClinicalMetadataTest(unittest.TestCase):
    def test_ucsd_v2_keeps_cohort_diagnosis_and_pathology_separate(self) -> None:
        conn = CLINICAL.init_db(Path(":memory:"), replace=False)
        self.addCleanup(conn.close)
        row = {
            "short_title": "UCSD-VS-Longitudinal",
            "download_id": "54678",
            "download_title": "Clinical Data",
            "download_url": "https://example.test/clinical.tsv",
            "date_updated": "2026-12-16",
            "file_types": '["TSV"]',
        }
        data = (
            "Exam ID\tPatient ID\tCohort diagnosis\tPathology\tAge at scan (years)\n"
            "VS_0001_01\tVS_0001\tRadiographically diagnosed VS\tNot applicable\t52\n"
            "VS_0002_01\tVS_0002\tHistologically confirmed schwannoma\tSchwannoma\t51\n"
            "VS_0003_01\tVS_0003\tHistologically confirmed VS mimic\tGanglioneuroma\t55\n"
            "VS_0003_02\tVS_0003\tHistologically confirmed VS mimic\tGanglioneuroma\t56\n"
        ).encode()
        self.assertEqual(CLINICAL.ingest_official_bytes(
            conn, row, source_id="ucsd-v2", signature="test", data=data,
        ), (4, 3))
        CLINICAL.materialize_clinical_qc(conn)
        CLINICAL.materialize_subjects(conn)
        summaries = conn.execute(
            """SELECT subject_id, primary_diagnosis,
                      json_extract(resolved_values_json, '$.pathology'),
                      age_at_imaging_years
               FROM clinical_subjects ORDER BY subject_id"""
        )
        self.assertEqual([tuple(item) for item in summaries], [
            ("VS_0001", "Radiographically diagnosed VS", "Not applicable", None),
            ("VS_0002", "Histologically confirmed schwannoma", "Schwannoma", None),
            ("VS_0003", "Histologically confirmed VS mimic", "Ganglioneuroma", None),
        ])
        facts = conn.execute(
            """SELECT concept, original_column, COUNT(*) FROM clinical_facts
               GROUP BY concept, original_column ORDER BY concept"""
        )
        self.assertEqual([tuple(item) for item in facts], [
            ("pathology", "Pathology", 4),
            ("primary_diagnosis", "Cohort diagnosis", 4),
        ])
        self.assertEqual(CLINICAL.concept_for_source_column("Other", "Pathology"),
                         "primary_diagnosis")

    def test_ucsd_scan_age_hold_preserves_v1_facts_across_successive_builds(self) -> None:
        source_id = "tcia-download:ucsdvslongitudinal:54678"
        title = "UCSD-VS-Longitudinal"
        source_kind = "tcia_clinical_download"
        historical_digest = "3e82c89d3d59c1e1fef8ba3eca86baaa4aeedce96e3357e1d97a1ddcdba1e39d"
        current_digest = "16a5db1f4210e5d90a0daaf4e32cae0f72926901c1314e5f4ccb241272821383"

        def load_fixture(db, *, historical):
            CLINICAL.insert_source(
                db, source_id=source_id, source_kind=source_kind, short_title=title,
                source_signature_value="fixture", source_date="2026-04-21" if historical else "2026-12-16",
                artifact_sha256=historical_digest if historical else current_digest,
            )
            for row_number in range(1, 571):
                subject = f"VS_{(row_number - 1) % 191 + 1:04d}"
                exam = f"{subject}_{(row_number - 1) // 191 + 1:02d}"
                row = {"ID": exam, "Age at scan": "42.5"} if historical else {
                    "Exam ID": exam, "Age at scan (years)": "53",
                }
                facts = [("age_at_imaging_years", "42.5", "Age at scan", "years")] if historical else []
                CLINICAL.insert_row_and_facts(
                    db, source_id=source_id, source_kind=source_kind, short_title=title,
                    subject_id=subject, table_name="fixture", row_number=row_number, row=row, facts=facts,
                )

        def age_facts(db):
            return [tuple(row) for row in db.execute(
                "SELECT fact_id, source_row_id, subject_key, value_text, value_resolved "
                "FROM clinical_facts ORDER BY fact_id"
            )]

        with tempfile.TemporaryDirectory() as temp:
            prior_path = Path(temp) / "prior.sqlite"
            first_path = Path(temp) / "first.sqlite"
            with CLINICAL.closing(CLINICAL.init_db(prior_path, replace=False)) as prior:
                load_fixture(prior, historical=True)
                expected = age_facts(prior)
                prior.commit()
            for out, previous in [(first_path, prior_path), (Path(":memory:"), first_path)]:
                with CLINICAL.closing(CLINICAL.init_db(out, replace=False)) as candidate:
                    load_fixture(candidate, historical=False)
                    with self.assertRaisesRegex(RuntimeError, "requires the published clinical database"):
                        CLINICAL.carry_forward_ucsd_scan_ages(candidate, None)
                    info = CLINICAL.carry_forward_ucsd_scan_ages(candidate, previous)
                    self.assertEqual(info["facts"], 570)
                    self.assertEqual(age_facts(candidate), expected)
                    self.assertEqual(candidate.execute(
                        "SELECT DISTINCT source_id FROM clinical_facts"
                    ).fetchone()[0], f"{source_id}:v1-scan-age")
                    CLINICAL.materialize_clinical_qc(candidate)
                    CLINICAL.materialize_subjects(candidate)
                    self.assertEqual([tuple(row) for row in candidate.execute(
                        "SELECT age_at_imaging_years, COUNT(*) FROM clinical_subjects GROUP BY 1"
                    )], [("42.5", 191)])
                    candidate.commit()

    def test_tcga_gbm_radiogenomics_imports_clinical_sheet_only(self) -> None:
        try:
            import pandas as pd
        except ImportError:
            self.skipTest("pandas is required for workbook header parsing")

        conn = CLINICAL.init_db(Path(":memory:"), replace=False)
        self.addCleanup(conn.close)
        title = "TCGA-GBM-Radiogenomics"
        source_id = "tcia-download:tcgagbmradiogenomics:45597"
        url = "https://example.test/Gutman2012_Supp.xlsx"
        row = {
            "short_title": title, "download_id": "45597", "download_title": "Supplement",
            "download_url": url, "date_updated": "", "file_types": '["XLSX"]',
        }
        frames = [
            (f"{url}::ClinicalData", pd.DataFrame([
                [None, None, None, None, "Comment"],
                ["Subject", "days_to_death", "CURATED_DAYS_TO_DEATH", "SurvivalDays", None],
                ["TCGA-06-0118", 28, 28, 29, "Subsequently disqualified from TCGA"],
                ["TCGA-06-0119", 42, 42, 43, None],
            ], dtype=object)),
            (f"{url}::VASARI Single Reader", CLINICAL.SimpleFrame(
                ["Case"], [{"Case": "TCGA-06-0119"}],
            )),
        ]
        with patch.object(CLINICAL, "read_tables", return_value=frames):
            self.assertEqual(CLINICAL.ingest_official_bytes(
                conn, row, source_id=source_id, signature="test", data=b"test",
            ), (2, 2))
        digest = CLINICAL.sha256_bytes(CLINICAL.json_dumps(["tcga-06-0119"]).encode())
        with patch.dict(CLINICAL.REVIEWED_IMAGING_ID_DIGESTS, {"45597": digest}):
            result = CLINICAL.promote_verified_inventory_cohorts(conn)
        self.assertEqual(result[title]["promoted_imaging_subjects"], 1)
        imported = conn.execute(
            """SELECT subject_id, table_name, row_number, has_imaging, json_extract(row_json, '$.Comment')
               FROM clinical_rows ORDER BY row_number"""
        ).fetchall()
        self.assertEqual([tuple(item) for item in imported], [
            ("TCGA-06-0118", f"{url}::ClinicalData", 4, 0, "Subsequently disqualified from TCGA"),
            ("TCGA-06-0119", f"{url}::ClinicalData", 5, 1, ""),
        ])
        self.assertEqual({row[0] for row in conn.execute("SELECT concept FROM clinical_facts")}, {
            "days_to_death", "study_curated_days_to_death", "overall_survival_days",
        })

    def test_reviewed_partial_imports_route_only_unresolved_ids_to_qc(self) -> None:
        conn = CLINICAL.init_db(Path(":memory:"), replace=False)
        self.addCleanup(conn.close)
        cases = [
            ("REMBRANDT", "43413", "report", "Sample",
             ["900_00_1234", "HF0652.4"], "900-00-1234"),
            ("CT COLONOGRAPHY", "55784", None, "Blinded_ID",
             ["1.3.6.1.4.1.9328.50.4.0546", "1.3.6.1.4.1.9328.50.4.0456"],
             "1.3.6.1.4.1.9328.50.4.0546"),
            ("Healthy-Total-Body-CTs", "42743", "HS_All", "Subject Number",
             ["Healthy-Total-Body-CTs-001", "Average", "Std Dev", "Min", "Max"],
             "Healthy-Total-Body-CTs-001"),
        ]
        for title, download, sheet, column, ids, imaging_id in cases:
            url = "https://example.test/clinical.xlsx" if sheet else "https://example.test/clinical.tsv"
            table = f"{url}::{sheet}" if sheet else url
            CLINICAL.promote_imaging_subject_ids(conn, title, {imaging_id}, "test")
            row = {
                "short_title": title, "download_id": download, "download_title": "Clinical data",
                "download_url": url, "date_updated": "", "file_types": "[]",
            }
            frame = CLINICAL.SimpleFrame([column], [{column: raw_id} for raw_id in ids])
            with patch.object(CLINICAL, "read_tables", return_value=[(table, frame)]):
                self.assertEqual(CLINICAL.ingest_official_bytes(
                    conn, row, source_id=download, signature="test", data=b"test",
                ), (1, 1))
            result = conn.execute(
                "SELECT subject_id, has_imaging, row_number, row_json FROM clinical_rows WHERE source_id=?",
                (download,),
            ).fetchone()
            self.assertEqual(tuple(result[:3]), (imaging_id, 1, 2))
            self.assertEqual(json.loads(result[3])[column], ids[0])
        CLINICAL.materialize_clinical_qc(conn)
        findings = conn.execute(
            """SELECT source_id, original_value, review_status FROM clinical_qc_findings
               WHERE rule_id='official_subject_id_unresolved' ORDER BY source_id"""
        ).fetchall()
        self.assertEqual([tuple(item) for item in findings], [
            ("43413", "HF0652.4", "open"),
            ("55784", "1.3.6.1.4.1.9328.50.4.0456", "open"),
        ])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM clinical_build_warnings").fetchone()[0], 2)

    def test_reviewed_brats_mapping_is_download_and_sheet_scoped(self) -> None:
        conn = CLINICAL.init_db(Path(":memory:"), replace=False)
        self.addCleanup(conn.close)
        title = "BraTS-Africa"
        CLINICAL.promote_imaging_subject_ids(conn, title, {"BraTS-SSA-00012-000"}, "test")
        row = {
            "short_title": title, "download_id": "49481", "download_title": "Clinical data",
            "download_url": "https://example.test/clinical.xlsx", "date_updated": "",
            "file_types": '["XLSX"]',
        }
        columns = ["Subject ID (0x)", "Center"]
        frames = [
            (f"{row['download_url']}::{sheet}", CLINICAL.SimpleFrame(
                columns, [dict(zip(columns, (12, "Example")))] if sheet == "95 Glioma" else [],
            ))
            for sheet in ("51 OtherNeoplasms", "95 Glioma")
        ]
        with patch.object(CLINICAL, "read_tables", return_value=frames):
            self.assertEqual(CLINICAL.ingest_official_bytes(
                conn, row, source_id="reviewed", signature="sig", data=b"test",
            ), (1, 1))
            self.assertEqual(CLINICAL.ingest_official_bytes(
                conn, dict(row, download_id="other"), source_id="other",
                signature="sig", data=b"test",
            ), (0, 0))
        result = conn.execute(
            """SELECT subject_id, has_imaging, json_extract(row_json, '$."Subject ID (0x)"')
               FROM clinical_rows"""
        ).fetchone()
        self.assertEqual(tuple(result), ("BraTS-SSA-00012-000", 1, "12"))

    def test_reviewed_inventory_cohort_rejects_same_size_with_wrong_ids(self) -> None:
        conn = CLINICAL.init_db(Path(":memory:"), replace=False)
        self.addCleanup(conn.close)
        source = "tcia-download:bratsafrica:49481"
        title = "BraTS-Africa"
        CLINICAL.insert_source(
            conn, source_id=source, source_kind="tcia_clinical_download",
            short_title=title, source_signature_value="sig",
        )
        CLINICAL.insert_row_and_facts(
            conn, source_id=source, source_kind="tcia_clinical_download",
            short_title=title, subject_id="BraTS-SSA-00012-000", table_name="95 Glioma",
            row_number=2, row={"Subject ID (0x)": "12"}, facts=[], has_imaging=True,
        )
        for expected_id, expected_status, has_imaging in (
            ("brats-ssa-00013-000", "manual_review", 0),
            ("brats-ssa-00012-000", "verified", 1),
        ):
            digest = CLINICAL.sha256_bytes(CLINICAL.json_dumps([expected_id]).encode())
            with patch.dict(CLINICAL.REVIEWED_IMAGING_ID_DIGESTS, {"49481": digest}):
                result = CLINICAL.promote_verified_inventory_cohorts(conn)
            self.assertEqual(result[title]["status"], expected_status)
            self.assertEqual(conn.execute("SELECT has_imaging FROM clinical_rows").fetchone()[0],
                             has_imaging)
        self.assertEqual(conn.execute(
            "SELECT imaging_source FROM clinical_imaging_subjects"
        ).fetchone()[0], CLINICAL.REVIEWED_IMAGING_SOURCE)

    def test_nlst_duplicate_check_requires_identical_rows_and_multiplicity(self) -> None:
        conn = CLINICAL.init_db(Path(":memory:"), replace=False)
        self.addCleanup(conn.close)
        tables = []
        for suffix in sorted(CLINICAL.NLST_IDC_TABLES):
            source = f"idc-clinical:nlst:nlst_{suffix}"
            CLINICAL.insert_source(
                conn, source_id=source, source_kind="idc_clinical",
                short_title="NLST", source_signature_value="sig",
            )
            conn.execute(
                """INSERT INTO clinical_idc_tables
                   (collection_id, short_title, table_name, idc_version, source_id,
                    column_count, row_count, subject_count, subjects_with_imaging, ingest_status)
                   VALUES ('nlst', 'NLST', ?, 'test', ?, 3, 2, 1, 1, 'loaded')""",
                (f"nlst_{suffix}", source),
            )
            for number in (2, 3):
                CLINICAL.insert_row_and_facts(
                    conn, source_id=source, source_kind="idc_clinical",
                    short_title="NLST", table_name=f"nlst_{suffix}", subject_id="1",
                    row_number=number, row={"pid": "1", "value": "same", "dicom_patient_id": "1"},
                    facts=[], has_imaging=True,
                )
            tables.append((f"archive.zip!/nlst_780_{suffix}_idc_20210527.csv",
                           CLINICAL.SimpleFrame(["pid", "value"], [
                               {"pid": "1", "value": "same "}, {"pid": "1", "value": "same"},
                           ])))
        result = CLINICAL.verify_nlst_duplicates(conn, tables)
        self.assertEqual(sum(item["rows"] for item in result.values()), 10)
        changed = CLINICAL.SimpleFrame(["pid", "value"], [
            {"pid": "1", "value": "same"}, {"pid": "1", "value": "changed"},
        ])
        with self.assertRaisesRegex(ValueError, "contents differ"):
            CLINICAL.verify_nlst_duplicates(conn, [(tables[0][0], changed), *tables[1:]])

    def test_hnscc_3dct_rt_preserves_merged_participant_phases(self) -> None:
        from types import SimpleNamespace

        def sheet(name, values, merges=()):
            return SimpleNamespace(
                name=name, nrows=len(values), row_values=values.__getitem__,
                cell_value=lambda r, c: values[r][c], merged_cells=merges,
            )

        structures = [
            ["", "HN_P", "Cord"], ["Original", 7, "Cord A"],
            ["Mid", "", "Cord B"], ["Near Post", "", "Cord C"],
        ]
        sheets = [
            sheet("Table 1 CT Date ", [
                ["HN_P", "Pre-Tx (Days)", "Mid-Tx (Days)", "Post-Tx (Days)",
                 "Number of slices per CT Image", "", ""],
                ["", "", "", "", "Pre-Tx", "Mid-Tx", "Post-Tx"],
                [7, -10, 12, 33, 100, 102, 104],
                ["", 36, "", "", "", "", ""],
            ]),
            sheet("Table 2 Demographics", [["HN_P", "Sex"], [7, "F"]]),
            sheet("Table 3 CT Intensity (HU)", [["CT number", "Density"], [0, 1]]),
            sheet("Table 4 Structures", structures, [(1, 4, 1, 2)]),
            sheet("Table 5 PTV", [["HN_P", "PTV1"], [7, "a"]]),
            sheet("Table 6 Dose_fx", [["HN_P", "Total Dose (GY)"], [7, 60]]),
            sheet("Table 7 Outcomes", [["HN_P", "Outcome Mid Treatment (tx)"], [7, "a"]]),
            sheet("Table 8 Weight", [["HN_P", "Pre-tx Weight (lbs)"], [7, 155]]),
        ]
        workbook = SimpleNamespace(
            sheets=lambda: sheets, sheet_names=lambda: [sheet.name for sheet in sheets],
        )
        title = "HNSCC-3DCT-RT"
        conn = CLINICAL.init_db(Path(":memory:"), replace=False)
        self.addCleanup(conn.close)
        CLINICAL.promote_imaging_subject_ids(conn, title, {"HN_P007"}, "test")
        row = {
            "short_title": title, "download_id": "42355", "download_title": "Clinical data",
            "download_url": "https://example.test/clinical.xls", "date_updated": "",
            "file_types": '["XLS"]',
        }
        with patch.object(
            CLINICAL, "read_hnscc_3dct_rt_tables",
            side_effect=lambda data, name: CLINICAL.hnscc_3dct_rt_workbook_tables(workbook, name),
        ):
            self.assertEqual(CLINICAL.ingest_official_bytes(
                conn, row, source_id="test", signature="test", data=b"test",
            ), (9, 1))
        phases = conn.execute(
            """SELECT subject_id, has_imaging, row_number,
                      json_extract(row_json, '$."Treatment Phase"'),
                      json_extract(row_json, '$.HN_P')
               FROM clinical_rows WHERE table_name LIKE '%::Table 4 Structures'
               ORDER BY row_number"""
        ).fetchall()
        self.assertEqual([tuple(row) for row in phases], [
            ("HN_P007", 1, 2, "Original", "7"),
            ("HN_P007", 1, 3, "Mid", ""),
            ("HN_P007", 1, 4, "Near Post", ""),
        ])
        ct_row = conn.execute(
            """SELECT row_number, row_json FROM clinical_rows
               WHERE table_name LIKE '%::Table 1 CT Date %'"""
        ).fetchone()
        self.assertEqual(ct_row["row_number"], 3)
        self.assertEqual(json.loads(ct_row["row_json"])["Number of slices per CT Image (Mid-Tx)"], "102")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM clinical_build_warnings").fetchone()[0], 0)
        structures[2][0] = "Unexpected phase"
        with self.assertRaisesRegex(ValueError, "invalid HN_P treatment-phase merge"):
            CLINICAL.hnscc_3dct_rt_workbook_tables(workbook, "clinical.xls")

    def test_radiomic_feature_standards_benchmark_is_not_clinical(self) -> None:
        row = {
            "short_title": "Radiomic-Feature-Standards",
            "download_id": "46073",
            "download_title": "Patient Dataset Results",
            "download_types": "[]",
            "data_types": '["Radiomic Feature"]',
            "file_types": '["XLSX"]',
            "description": "",
        }
        self.assertFalse(CLINICAL.is_clinical_download(row))
        self.assertEqual(row["data_types"], '["Radiomic Feature"]')
        self.assertTrue(CLINICAL.is_clinical_download(dict(row, download_id="99999")))
        self.assertTrue(CLINICAL.is_clinical_download(dict(row, short_title="Other")))

    def test_acrin_6685_ingests_csvs_alongside_spreadsheetml_dictionary(self) -> None:
        title = "ACRIN-HNSCC-FDG-PET-CT"
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as package:
            package.writestr("forms/A0.csv", "cn,entryage\n7,64\n105,70\n")
            package.writestr(
                "forms/QIN_6685 Data Dictionary.xls",
                '<?xml version="1.0"?>'
                '<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet"/>',
            )
        conn = CLINICAL.init_db(Path(":memory:"), replace=False)
        self.addCleanup(conn.close)
        CLINICAL.promote_imaging_subject_ids(
            conn, title, {"ACRIN-HNSCC-FDG-PET-CT-007"}, "test"
        )
        for download in ("41207", "41209"):
            row = {
                "short_title": title,
                "download_id": download,
                "download_title": "Clinical data",
                "download_url": "https://example.test/clinical.zip",
                "date_updated": "",
                "file_types": '["ZIP","CSV","XLS"]',
            }
            self.assertEqual(
                CLINICAL.ingest_official_bytes(
                    conn, row, source_id=download, signature=download,
                    data=archive.getvalue(),
                ),
                (2, 2),
            )
        rows = conn.execute(
            """SELECT DISTINCT subject_id, has_imaging, json_extract(row_json, '$.cn')
               FROM clinical_rows ORDER BY subject_id"""
        ).fetchall()
        self.assertEqual([tuple(row) for row in rows], [
            ("ACRIN-HNSCC-FDG-PET-CT-007", 1, "7"),
            ("ACRIN-HNSCC-FDG-PET-CT-105", 0, "105"),
        ])
        CLINICAL.materialize_subjects(conn)
        subjects = conn.execute(
            """SELECT subject_id, has_imaging, age_at_enrollment_years
               FROM agent_clinical_all_subjects ORDER BY subject_id"""
        ).fetchall()
        self.assertEqual([tuple(row) for row in subjects], [
            ("ACRIN-HNSCC-FDG-PET-CT-007", 1, "64"),
            ("ACRIN-HNSCC-FDG-PET-CT-105", 0, "70"),
        ])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM clinical_build_warnings").fetchone()[0], 0)
        self.assertIsNone(CLINICAL.choose_subject_column(["cn"], "Other"))
        self.assertEqual(CLINICAL.official_subject_id_mapping(title, "7A")[0], "7A")

    def test_identical_official_download_failures_stay_separate(self) -> None:
        conn = CLINICAL.init_db(Path(":memory:"), replace=False)
        self.addCleanup(conn.close)
        title = "ACRIN-HNSCC-FDG-PET-CT"
        for source in ("41207", "41209", "41209"):
            CLINICAL.warning(
                conn, "official_download_ingest_failed", "same parser failure",
                source_id=source, short_title=title,
            )
        CLINICAL.materialize_clinical_qc(conn)
        rows = conn.execute(
            """SELECT source_id, review_status FROM clinical_qc_findings
               WHERE rule_id = 'official_clinical_download_ingest_failure'
               ORDER BY source_id"""
        ).fetchall()
        self.assertEqual([tuple(row) for row in rows], [
            ("41207", "open"), ("41209", "open"),
        ])

    def test_acrin_6677_imports_both_cohorts_without_reference_tables(self) -> None:
        title = "ACRIN-DSC-MR-Brain"
        source_id = "tcia-download:acrindscmrbrain:41181"
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as package:
            package.writestr("Training-75/A0.csv", "cn,entryage\n7,64\n")
            package.writestr("Test-25/A0.csv", "cn,entryage\n106,70\n")
            package.writestr("Test-25/M7.csv", "cn,m7e1\n")
            package.writestr("Training-75/ACRIN_6677 Data Dictionary.xlsx", b"reference")
            package.writestr("Test-25/ACRIN_6677 Data Dictionary.xlsx", b"reference")
            package.writestr("Test-25/Form Description.pdf", b"reference")
        conn = CLINICAL.init_db(Path(":memory:"), replace=False)
        self.addCleanup(conn.close)
        CLINICAL.promote_imaging_subject_ids(
            conn, title, {"ACRIN-DSC-MR-Brain-007", "ACRIN-DSC-MR-Brain-106"}, "test"
        )
        row = {
            "short_title": title,
            "download_id": "41181",
            "download_title": "Clinical data",
            "download_url": "https://example.test/clinical.zip",
            "date_updated": "",
            "file_types": '["ZIP","CSV","XLSX","PDF"]',
        }
        self.assertEqual(
            CLINICAL.ingest_official_bytes(
                conn, row, source_id=source_id, signature="test",
                data=archive.getvalue(),
            ),
            (2, 2),
        )
        rows = conn.execute(
            """SELECT subject_id, has_imaging, table_name, json_extract(row_json, '$.cn')
               FROM clinical_rows ORDER BY subject_id"""
        ).fetchall()
        self.assertEqual([tuple(row) for row in rows], [
            ("ACRIN-DSC-MR-Brain-007", 1, "https://example.test/clinical.zip!/Training-75/A0.csv", "7"),
            ("ACRIN-DSC-MR-Brain-106", 1, "https://example.test/clinical.zip!/Test-25/A0.csv", "106"),
        ])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM clinical_build_warnings").fetchone()[0], 0)
        CLINICAL.materialize_subjects(conn)
        facts = conn.execute(
            """SELECT has_imaging, age_at_enrollment_years
               FROM agent_clinical_all_subjects ORDER BY subject_id"""
        ).fetchall()
        self.assertEqual([tuple(fact) for fact in facts], [(1, "64"), (1, "70")])

    def test_acrin_clinical_packages_keep_unmatched_cases_and_skip_references(self) -> None:
        for title, download, case, expected, references in (
            ("ACRIN-Contralateral-Breast-MR", "41171", "1007",
             "ACRIN-Contralateral-Breast-MR-1007",
             ("QIN_6667 Data Dictionary reviewed.xlsx",
              "6667_FormDictionary reviewed.csv", "6667_A0_Dictionary reviewed.csv")),
            ("ACRIN-FLT-Breast", "41227", "7", "ACRIN-FLT-Breast_007",
             ("6688 Form list - Description.xlsx", "QIN_6688 Data Dictionary.xlsx")),
            ("ACRIN-NSCLC-FDG-PET", "41261", "7", "ACRIN-NSCLC-FDG-PET-007",
             ("QIN_6668 Data Dictionary.xls",)),
            ("ACRIN-NSCLC-FDG-PET", "41263", "7", "ACRIN-NSCLC-FDG-PET-007",
             ("ACRIN 6668 - QIN_6668 Case Sample2018-02-02.xlsx",
              "ACRIN 6668 QIN_6668 Data Dictionary.xlsx")),
        ):
            with self.subTest(download=download):
                archive = io.BytesIO()
                with zipfile.ZipFile(archive, "w") as package:
                    package.writestr("forms/A0.csv", f"cn,entryage\n{case},64\n19,70\n")
                    for name in references:
                        package.writestr(f"forms/{name}", "cn,entryage\n17,84\n")
                conn = CLINICAL.init_db(Path(":memory:"), replace=False)
                self.addCleanup(conn.close)
                CLINICAL.promote_imaging_subject_ids(conn, title, {expected}, "test")
                row = {
                    "short_title": title,
                    "download_id": download,
                    "download_title": "Clinical data",
                    "download_url": "https://example.test/clinical.zip",
                    "date_updated": "",
                    "file_types": '["ZIP","CSV","XLSX"]',
                }
                self.assertEqual(CLINICAL.ingest_official_bytes(
                    conn, row, source_id=download, signature="test",
                    data=archive.getvalue(),
                ), (2, 2))
                CLINICAL.materialize_subjects(conn)
                self.assertEqual(conn.execute(
                    "SELECT COUNT(*) FROM clinical_build_warnings"
                ).fetchone()[0], 0)
                observed = conn.execute(
                    """SELECT subject_id, has_imaging, age_at_enrollment_years
                       FROM agent_clinical_all_subjects ORDER BY has_imaging DESC"""
                ).fetchall()
                clinical_only = expected[:-max(3, len(case))] + "019"
                self.assertEqual([tuple(subject) for subject in observed], [
                    (expected, 1, "64"),
                    (clinical_only, 0, "70"),
                ])

    def test_kirc_sex_at_birth_uses_exact_gdc_demographic_field(self) -> None:
        conn = CLINICAL.init_db(Path(":memory:"), replace=False)
        for source, column, value in (
            ("cda", "sex", "Male"), ("idc_clinical", "gender", "FEMALE"),
        ):
            CLINICAL.insert_source(
                conn, source_id=source, source_kind=source, short_title="TCGA-KIRC",
                source_signature_value=source,
            )
            CLINICAL.insert_row_and_facts(
                conn, source_id=source, source_kind=source, short_title="TCGA-KIRC",
                subject_id="case-1", table_name=source, row_number=1, row={column: value},
                facts=[("sex_at_birth", value, column, None)],
                fact_provenance={"source": source},
            )
        case = {
            "case_id": "gdc-case-1", "submitter_id": "CASE-1",
            "project": {"project_id": "TCGA-KIRC"},
            "demographic": {"gender": "female"},
        }
        for demographic, expected in (({"gender": "female"}, 0), ({"sex_at_birth": "female"}, 1)):
            case["demographic"] = demographic
            payload = json.dumps({"data": {"hits": [case], "pagination": {"total": 1}}}).encode()
            with patch.object(CLINICAL, "fetch_url", return_value=payload):
                self.assertEqual(
                    CLINICAL.apply_tcga_kirc_sex_at_birth(conn, timeout=1, max_bytes=10000),
                    {"candidates": 1, "matched": expected},
                )
        CLINICAL.materialize_subjects(conn)
        row = conn.execute("SELECT sex_at_birth,resolved_sources_json,conflicts_json FROM clinical_subjects").fetchone()
        self.assertEqual(row["sex_at_birth"], "Female")
        self.assertEqual(
            json.loads(row["resolved_sources_json"])["sex_at_birth"]["source_kind"],
            "gdc_tcga_kirc_sex_at_birth",
        )
        self.assertEqual(
            {fact["source_value"] for fact in json.loads(row["conflicts_json"])["sex_at_birth"]},
            {"female", "Male"},
        )
        cda = conn.execute(
            """SELECT value_text,provenance_json,row_json FROM clinical_facts
               JOIN clinical_rows USING(source_row_id) WHERE source_kind='cda'"""
        ).fetchone()
        self.assertEqual(tuple(cda), ("Male", '{"row_number":1,"source":"cda","table_name":"cda"}', '{"sex":"Male"}'))

    def test_tcga_vital_status_keeps_disputed_intervals_as_source_facts(self) -> None:
        conn = CLINICAL.init_db(Path(":memory:"), replace=False)
        title = "TCGA-TEST"
        for kind in ("cda", "idc_clinical"):
            CLINICAL.insert_source(
                conn, source_id=kind, source_kind=kind, short_title=title,
                source_signature_value=kind,
            )
        cases = []
        for index, (subject, before, after, idc_days, gdc_days) in enumerate(
            (("confirmed", "Alive", "Dead", "47", 47),
             ("disputed", "Alive", "Dead", "100", 80),
             ("reversal", "Dead", "Alive", None, 22)), start=1,
        ):
            for source, status, days in (("cda", before, None), ("idc_clinical", after, idc_days)):
                raw = {"vital_status": status}
                if days is not None:
                    raw["days_to_death"] = days
                CLINICAL.insert_row_and_facts(
                    conn, source_id=source, source_kind=source, short_title=title,
                    subject_id=subject, table_name=source, row_number=index, row=raw,
                    facts=[(concept, value, concept, None) for concept, value in raw.items()],
                )
            cases.append({
                "case_id": f"gdc-{subject}", "submitter_id": subject.upper(),
                "project": {"project_id": title},
                "demographic": {"vital_status": "Dead", "days_to_death": gdc_days},
            })
        payload = json.dumps({"data": {"hits": cases, "pagination": {"total": 3}}}).encode()
        with patch.object(CLINICAL, "fetch_url", return_value=payload):
            self.assertEqual(
                CLINICAL.apply_tcga_vital_status(conn, timeout=1, max_bytes=10000),
                {"candidates": 3, "matched": 3, "intervals_confirmed": 1, "intervals_held": 1},
            )
        CLINICAL.materialize_clinical_qc(conn)
        CLINICAL.materialize_subjects(conn)
        self.assertEqual([tuple(row) for row in conn.execute(
            "SELECT subject_id,vital_status,days_to_death FROM clinical_subjects ORDER BY subject_id"
        )], [("confirmed", "Dead", "47"), ("disputed", "Dead", None), ("reversal", "Dead", None)])
        self.assertEqual([tuple(row) for row in conn.execute(
            """SELECT source_kind,value_text,json_extract(provenance_json,'$.gdc_case_id')
               FROM clinical_facts WHERE subject_id='disputed' AND concept='days_to_death'
               ORDER BY source_kind"""
        )], [("gdc_tcga_vital_status", "80", "gdc-disputed"), ("idc_clinical", "100", None)])
        resolved = conn.execute(
            "SELECT resolved_values_json,conflicts_json FROM clinical_subjects WHERE subject_id='disputed'"
        ).fetchone()
        self.assertNotIn("days_to_death", json.loads(resolved[0]))
        self.assertEqual({r["value"] for r in json.loads(resolved[1])["days_to_death"]}, {"80", "100"})

    def test_tcga_split_stage_requires_typed_agreement_on_primary_diagnosis(self) -> None:
        conn = CLINICAL.init_db(Path(":memory:"), replace=False)
        title = "TCGA-TEST"
        for kind in ("cda", "idc_clinical"):
            CLINICAL.insert_source(
                conn, source_id=kind, source_kind=kind, short_title=title,
                source_signature_value=kind,
            )
        cases = []
        for index, subject in enumerate(("confirmed", "held"), start=1):
            for source, raw in (
                ("cda", {"stage": "Stage I"}),
                ("idc_clinical", {"clinical_stage": "Stage III", "pathologic_stage": "Stage II"}),
            ):
                CLINICAL.insert_row_and_facts(
                    conn, source_id=source, source_kind=source, short_title=title,
                    subject_id=subject, table_name=source, row_number=index, row=raw,
                    facts=[("stage", value, column, None) for column, value in raw.items()],
                )
            primary = {"classification_of_tumor": "primary", "diagnosis_id": f"d-{subject}"}
            if subject == "confirmed":
                primary.update(ajcc_clinical_stage="Stage III", ajcc_pathologic_stage="Stage II")
            cases.append({
                "case_id": f"case-{subject}", "submitter_id": subject.upper(),
                "project": {"project_id": title},
                "diagnoses": [primary, {
                    "classification_of_tumor": "Prior primary", "diagnosis_id": f"old-{subject}",
                    "ajcc_clinical_stage": "Stage III", "ajcc_pathologic_stage": "Stage II",
                }],
            })
        before = [tuple(row) for row in conn.execute(
            "SELECT fact_id,value_text FROM clinical_facts WHERE source_kind='cda' ORDER BY fact_id"
        )]
        payload = json.dumps({"data": {"hits": cases, "pagination": {"total": 2}}}).encode()
        with patch.object(CLINICAL, "fetch_url", return_value=payload):
            for _ in range(2):
                self.assertEqual(
                    CLINICAL.apply_tcga_primary_diagnosis_stages(conn, timeout=1, max_bytes=10000),
                    {"candidates": 2, "clinical_stage": 1, "pathologic_stage": 1, "held": 1},
                )
        CLINICAL.materialize_subjects(conn)
        self.assertEqual([tuple(row) for row in conn.execute(
            "SELECT subject_id,stage,clinical_stage,pathologic_stage "
            "FROM agent_clinical_all_subjects ORDER BY subject_id"
        )], [("confirmed", "Stage I", "Stage III", "Stage II"), ("held", "Stage I", None, None)])
        self.assertEqual([tuple(row) for row in conn.execute(
            "SELECT fact_id,value_text FROM clinical_facts WHERE source_kind='cda' ORDER BY fact_id"
        )], before)
        self.assertEqual({tuple(row) for row in conn.execute(
            "SELECT concept,value_text FROM clinical_facts "
            "WHERE source_kind='idc_clinical' AND subject_id='held'"
        )}, {("clinical_stage", "Stage III"), ("pathologic_stage", "Stage II")})

    def test_tcga_split_stage_is_independent_of_idc_row_position(self) -> None:
        title = "TCGA-TEST"
        observations = {
            "matched": {"clinical_stage": "Stage II", "pathologic_stage": "Stage I"},
            "same": {"clinical_stage": "Stage I", "pathologic_stage": "Stage I"},
            "missing": {"clinical_stage": "Not Reported", "pathologic_stage": "Stage I"},
        }
        primary_case = {
            "case_id": "case-matched",
            "submitter_id": "MATCHED",
            "project": {"project_id": title},
            "diagnoses": [{
                "classification_of_tumor": "primary",
                "diagnosis_id": "diagnosis-matched",
                "ajcc_clinical_stage": "Stage II",
                "ajcc_pathologic_stage": "Stage I",
            }],
        }
        for subjects in (("matched", "same", "missing"), ("missing", "matched", "same")):
            with self.subTest(subjects=subjects):
                conn = CLINICAL.init_db(Path(":memory:"), replace=False)
                self.addCleanup(conn.close)
                for source in ("cda", "idc_clinical"):
                    CLINICAL.insert_source(
                        conn, source_id=source, source_kind=source, short_title=title,
                        source_signature_value=source,
                    )
                for index, subject in enumerate(subjects, start=1):
                    for source, raw in (
                        ("cda", {"stage": "Stage I"}),
                        ("idc_clinical", observations[subject]),
                    ):
                        CLINICAL.insert_row_and_facts(
                            conn, source_id=source, source_kind=source, short_title=title,
                            subject_id=subject, table_name=source, row_number=index, row=raw,
                            facts=[("stage", value, column, None) for column, value in raw.items()],
                        )
                with patch.object(CLINICAL, "fetch_gdc_project_cases", return_value=[primary_case]):
                    self.assertEqual(
                        CLINICAL.apply_tcga_primary_diagnosis_stages(conn, timeout=1, max_bytes=10000),
                        {"candidates": 1, "clinical_stage": 1, "pathologic_stage": 1, "held": 0},
                    )
                CLINICAL.materialize_subjects(conn)
                self.assertEqual([tuple(row) for row in conn.execute(
                    """SELECT subject_id, clinical_stage, pathologic_stage
                       FROM agent_clinical_all_subjects ORDER BY subject_id"""
                )], [("matched", "Stage II", "Stage I"), ("missing", None, None), ("same", None, None)])

    def test_cptac_primary_site_requires_unique_gdc_case_and_preserves_observation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(Path(directory) / "sites.sqlite", replace=True)
            for title, subject in (
                ("CPTAC-HNSCC", "matched"),
                ("CPTAC-HNSCC", "duplicate"),
                ("CPTAC-HNSCC", "missing"),
                ("OTHER", "matched"),
            ):
                for kind, column, value in (
                    ("cda", "observed_anatomic_site", "Head and neck"),
                    ("idc_clinical", "primary_site", "Other and ill-defined sites"),
                ):
                    source = f"{title}:{subject}:{kind}"
                    CLINICAL.insert_source(
                        conn, source_id=source, source_kind=kind, short_title=title,
                        source_signature_value=source,
                    )
                    CLINICAL.insert_row_and_facts(
                        conn, source_id=source, source_kind=kind, short_title=title,
                        subject_id=subject, table_name=kind, row_number=1,
                        row={column: value}, facts=[("primary_site", value, column, None)],
                    )
            cases = [
                {"case_id": f"case-{index}", "submitter_id": subject,
                 "project": {"project_id": project}, "primary_site": ["Larynx"]}
                for index, (subject, project) in enumerate(
                    [("MATCHED", "CPTAC-3"), ("duplicate", "CPTAC-3"), ("duplicate", "CPTAC-2")]
                )
            ]
            payload = json.dumps({"data": {"hits": cases, "pagination": {"total": 3}}}).encode()
            with patch.object(CLINICAL, "fetch_url", return_value=payload):
                self.assertEqual(
                    CLINICAL.apply_cptac_gdc_primary_sites(conn, timeout=1, max_bytes=10000),
                    {"candidates": 3, "matched": 1, "observed_facts_separated": 1},
                )
                self.assertEqual(
                    CLINICAL.apply_cptac_gdc_primary_sites(conn, timeout=1, max_bytes=10000),
                    {"candidates": 3, "matched": 1, "observed_facts_separated": 0},
                )
            CLINICAL.materialize_subjects(conn)
            facts = conn.execute(
                """SELECT f.concept, f.value_text, r.row_json FROM clinical_facts f
                   JOIN clinical_rows r USING(source_row_id)
                   WHERE f.short_title='CPTAC-HNSCC' AND f.subject_id='matched' AND f.source_kind='cda'"""
            )
            self.assertEqual([tuple(row) for row in facts], [
                ("observed_anatomic_site", "Head and neck", '{"observed_anatomic_site":"Head and neck"}'),
            ])
            self.assertEqual([tuple(row) for row in conn.execute(
                "SELECT short_title, subject_id, primary_site FROM clinical_subjects ORDER BY 1,2"
            )], [
                ("CPTAC-HNSCC", "duplicate", "Other and ill-defined sites"),
                ("CPTAC-HNSCC", "matched", "Larynx"),
                ("CPTAC-HNSCC", "missing", "Other and ill-defined sites"),
                ("OTHER", "matched", "Other and ill-defined sites"),
            ])

    def test_equivalent_ethnicity_labels_preserve_raw_evidence_and_fact_ids(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(Path(directory) / "ethnicity.sqlite", replace=True)
            for index, (source, label) in enumerate(
                (
                    ("cda", "Non-Hispanic"),
                    ("idc_clinical", "NOT HISPANIC OR LATINO"),
                    ("tcia_clinical_download", "Hispanic or Latino"),
                )
            ):
                CLINICAL.insert_source(
                    conn, source_id=source, source_kind=source, short_title="TEST",
                    source_signature_value=source,
                )
                CLINICAL.insert_row_and_facts(
                    conn, source_id=source, source_kind=source, short_title="TEST",
                    subject_id="case-1" if index < 2 else "case-2",
                    table_name="clinical", row_number=index + 1,
                    row={"ethnicity": label}, facts=[("ethnicity", label, "ethnicity", None)],
                )
            raw_query = (
                "SELECT fact_id, value_text, row_json FROM clinical_facts "
                "JOIN clinical_rows USING(source_row_id) ORDER BY fact_id"
            )
            before = [tuple(row) for row in conn.execute(raw_query)]
            for _ in range(2):
                CLINICAL.materialize_clinical_qc(conn)
                CLINICAL.materialize_subjects(conn)
                self.assertEqual([tuple(row) for row in conn.execute(raw_query)], before)
                self.assertEqual(
                    [tuple(row) for row in conn.execute(
                        "SELECT value_text, value_resolved, value_normalized "
                        "FROM clinical_facts ORDER BY value_text"
                    )],
                    [
                        ("Hispanic or Latino", "Hispanic or Latino", "hispanic or latino"),
                        ("NOT HISPANIC OR LATINO", "Non-Hispanic", "non-hispanic"),
                        ("Non-Hispanic", "Non-Hispanic", "non-hispanic"),
                    ],
                )
                self.assertEqual(
                    [tuple(row) for row in conn.execute(
                        "SELECT ethnicity, conflict_count FROM clinical_subjects ORDER BY subject_key"
                    )],
                    [("Non-Hispanic", 0), ("Hispanic or Latino", 0)],
                )

    def test_nested_ldct_zip_tables_and_case_column(self) -> None:
        inner = io.BytesIO()
        with zipfile.ZipFile(inner, "w") as archive:
            archive.writestr(
                "Neuro_v11 2026.csv",
                "Case,SeriesUID,Finding\nN001,1.2.3,normal\n",
            )
            archive.writestr("~$ignored.xlsx", b"not an xlsx")
        outer = io.BytesIO()
        with zipfile.ZipFile(outer, "w") as archive:
            archive.writestr("CR_Head_v4 2026_07_21.zip", inner.getvalue())
        tables = CLINICAL.read_tables(outer.getvalue(), "ldct.zip")
        self.assertEqual(len(tables), 1)
        table_name, frame = tables[0]
        self.assertIn("CR_Head_v4 2026_07_21.zip", table_name)
        self.assertIn("Neuro_v11 2026.csv", table_name)
        self.assertEqual(
            CLINICAL.choose_subject_column(
                frame.columns, "LDCT-and-Projection-data"
            ),
            "Case",
        )
        self.assertEqual(next(frame.iterrows())[1]["Case"], "N001")

    def test_ldct_lesion_facts_do_not_select_participant_level_winners(
        self,
    ) -> None:
        self.assertEqual(
            CLINICAL.concept_for_source_column(
                "LDCT-and-Projection-data", "abdomen_diagnosis"
            ),
            "lesion_diagnosis",
        )
        self.assertEqual(
            CLINICAL.concept_for_source_column(
                "LDCT-and-Projection-data", "source_of_truth_histology"
            ),
            "lesion_histology",
        )
        self.assertEqual(
            CLINICAL.concept_for_source_column(
                "LDCT-and-Projection-data", "source_of_truth_progression"
            ),
            "lesion_progression",
        )
        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(
                Path(directory) / "ldct-lesions.sqlite", replace=True
            )
            source_row = {
                "short_title": "LDCT-and-Projection-data",
                "download_id": "42661",
                "download_title": "LDCT clinical package",
                "download_url": "https://example.test/ldct.csv",
                "date_updated": "2026-07-28",
                "file_types": '["CSV"]',
            }
            data = (
                "Case,SeriesUID,Lesion_ID,Diagnosis,Complete_Diagnosis,"
                "Final_Diagnosis,Histology,Progression\n"
                "L001,1.2.3,1,200,Metastasis-Colon,Confirmed metastasis,211,10\n"
                "L001,1.2.3,2,201,Cyst,Confirmed cyst,,11\n"
            ).encode("utf-8")
            rows, subjects = CLINICAL.ingest_official_bytes(
                conn,
                source_row,
                source_id="tcia-download:ldct:42661",
                signature="test",
                data=data,
            )
            self.assertEqual((rows, subjects), (2, 1))
            facts = conn.execute(
                """SELECT concept, value_text, provenance_json
                   FROM clinical_facts ORDER BY concept, value_text"""
            ).fetchall()
            self.assertEqual(
                sorted({row["concept"] for row in facts}),
                [
                    "lesion_complete_diagnosis",
                    "lesion_diagnosis",
                    "lesion_final_diagnosis",
                    "lesion_histology",
                    "lesion_progression",
                ],
            )
            self.assertEqual(
                {
                    json.loads(row["provenance_json"])["lesion_id"]
                    for row in facts
                },
                {"1", "2"},
            )
            self.assertTrue(
                all(
                    json.loads(row["provenance_json"])["series_uid"] == "1.2.3"
                    for row in facts
                )
            )

            CLINICAL.materialize_subjects(conn)
            subject = conn.execute(
                """SELECT primary_diagnosis, progression,
                          resolved_values_json, conflicts_json
                   FROM clinical_subjects"""
            ).fetchone()
            self.assertIsNone(subject["primary_diagnosis"])
            self.assertIsNone(subject["progression"])
            resolved = json.loads(subject["resolved_values_json"])
            self.assertFalse(
                CLINICAL.NON_SUBJECT_SUMMARY_CONCEPTS & resolved.keys()
            )
            conflicts = json.loads(subject["conflicts_json"])
            self.assertEqual(
                set(conflicts),
                {
                    "lesion_complete_diagnosis",
                    "lesion_diagnosis",
                    "lesion_final_diagnosis",
                    "lesion_progression",
                },
            )
            self.assertEqual(
                {item["value"] for item in conflicts["lesion_diagnosis"]},
                {"200", "201"},
            )
            conn.close()

    def test_ldct_neuro_rows_require_exact_general_commons_series_match(self) -> None:
        self.check_ldct_neuro_series_match(use_view=False)

    def test_ldct_neuro_rows_accept_projection_view_and_reject_wrong_series(self) -> None:
        self.check_ldct_neuro_series_match(use_view=True)

    def check_ldct_neuro_series_match(self, *, use_view: bool) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            controlled_path = root / "controlled.sqlite"
            with sqlite3.connect(controlled_path) as controlled:
                storage_name = "series_storage" if use_view else "radiology_series"
                controlled.execute(
                    f"""CREATE TABLE {storage_name} (
                           short_title TEXT, subject_id TEXT, series_id TEXT
                       )"""
                )
                controlled.executemany(
                    f"INSERT INTO {storage_name} VALUES (?, ?, ?)",
                    [
                        ("LDCT-and-Projection-data", "N001", "1.2.3"),
                        ("LDCT-and-Projection-data", "N002", "1.2.4"),
                        ("OTHER", "N999", "9.9.9"),
                    ],
                )
                if use_view:
                    controlled.execute(
                        "CREATE VIEW radiology_series AS SELECT * FROM series_storage"
                    )
            conn = CLINICAL.init_db(root / "clinical.sqlite", replace=True)
            loaded = CLINICAL.load_ldct_general_commons_imaging_subjects(
                conn, controlled_path
            )
            self.assertEqual(loaded["status"], "loaded")
            self.assertEqual(loaded["series"], 2)
            self.assertEqual(loaded["subjects"], 2)
            self.assertRegex(loaded["pair_sha256"], r"^[0-9a-f]{64}$")
            CLINICAL.insert_source(
                conn,
                source_id="tcia-download:ldct:42661",
                source_kind="tcia_clinical_download",
                short_title="LDCT-and-Projection-data",
                source_signature_value="fixture",
            )
            for row_number, (case, series_uid) in enumerate(
                (("L001", "7.1"), ("C001", "8.1"), ("N001", "1.2.3")),
                2,
            ):
                CLINICAL.insert_row_and_facts(
                    conn,
                    source_id="tcia-download:ldct:42661",
                    source_kind="tcia_clinical_download",
                    short_title="LDCT-and-Projection-data",
                    subject_id=case,
                    table_name="nested.xlsx::Sheet1",
                    row_number=row_number,
                    row={"Case": case, "SeriesUID": series_uid},
                    facts=[],
                    has_imaging=False,
                )
            result = CLINICAL.audit_ldct_official_cases(conn, controlled_path)
            self.assertEqual(
                result["subjects"],
                {"abdomen": 1, "chest": 1, "head_neuro": 1},
            )
            self.assertEqual(result["general_commons_exact_matches"], 1)
            self.assertEqual(result["promoted_imaging_subjects"], 1)
            self.assertEqual(
                [
                    row[0]
                    for row in conn.execute(
                        """SELECT subject_id FROM clinical_imaging_subjects
                           ORDER BY subject_id"""
                    )
                ],
                ["N001"],
            )
            self.assertEqual(
                conn.execute(
                    "SELECT has_imaging FROM clinical_rows WHERE subject_id='N001'"
                ).fetchone()[0],
                1,
            )
            conn.execute(
                """UPDATE clinical_rows SET row_json=?
                   WHERE subject_id='N001'""",
                (CLINICAL.json_dumps({"Case": "N001", "SeriesUID": "bad"}),),
            )
            with self.assertRaisesRegex(RuntimeError, "do not match"):
                CLINICAL.audit_ldct_official_cases(conn, controlled_path)
            conn.close()

    def test_manifest_separates_source_fetch_health_from_ingest_coverage(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = root / "clinical.sqlite"
            conn = CLINICAL.init_db(db, replace=True)
            conn.execute(
                """INSERT INTO clinical_downloads
                   (source_id,short_title,source_signature,ingest_status,
                    rows_loaded,subjects_loaded)
                   VALUES ('source-1','TEST','signature','ingest_failed',0,0)"""
            )
            CLINICAL.warning(
                conn,
                "missing_subject_column",
                "No patient identifier column was found.",
                source_id="source-1",
                short_title="TEST",
            )
            conn.commit()
            conn.close()

            ingest_manifest = CLINICAL.write_artifacts(
                db, None, root / "ingest-manifest.json"
            )
            self.assertEqual(
                ingest_manifest["source_status"]["official_clinical_downloads"],
                "live",
            )
            self.assertEqual(
                ingest_manifest["warning_summary"]["official_ingest_failures"],
                1,
            )
            self.assertEqual(
                ingest_manifest["warning_summary"]["official_fetch_failures"],
                0,
            )
            self.assertEqual(ingest_manifest["diagnostic_warning_count"], 1)
            self.assertEqual(
                ingest_manifest["warning_summary"]["clinical_build_warning_types"],
                {"missing_subject_column": 1},
            )
            self.assertRegex(
                ingest_manifest["diagnostic_warning_sha256"], r"^[0-9a-f]{64}$"
            )
            self.assertEqual(
                ingest_manifest["diagnostic_warning_sha256"],
                ingest_manifest["warning_summary"]["clinical_build_warnings_sha256"],
            )

            with sqlite3.connect(db) as conn:
                conn.execute(
                    "UPDATE clinical_downloads SET ingest_status='fetch_failed'"
                )
            fetch_manifest = CLINICAL.write_artifacts(
                db, None, root / "fetch-manifest.json"
            )
            self.assertEqual(
                fetch_manifest["source_status"]["official_clinical_downloads"],
                "failed",
            )
            self.assertEqual(
                fetch_manifest["warning_summary"]["official_fetch_failures"],
                1,
            )

    def test_tcga_lgg_mask_identifiers_and_duplicate_headers(self) -> None:
        self.assertEqual(
            CLINICAL.choose_subject_column(
                ["Tumor", "neoplasm_histologic_grade"], "TCGA-LGG-Mask"
            ),
            "Tumor",
        )
        self.assertEqual(
            CLINICAL.official_subject_id_mapping(
                "TCGA-LGG-Mask", "tcga-cs-4938"
            ),
            ("TCGA-CS-4938", "case_normalized_tcga_patient_id"),
        )
        self.assertEqual(
            CLINICAL.official_subject_id_mapping(
                "TCGA-LGG-Mask", "TCGA-EZ-7264A"
            ),
            ("TCGA-EZ-7264", "curator_reviewed_typo_alias"),
        )
        data = (
            "Tumor,neoplasm_histologic_grade,neoplasm_histologic_grade,"
            "IDH/1p19q Subtype,IDH/1p19q Subtype\n"
            "TCGA-CS-4938,G2,Grade II,IDHmut-non-codel,1\n"
        ).encode()
        tables = CLINICAL.read_tables(
            data, "clinical.csv", deduplicate_headers=True
        )
        frame = tables[0][1]
        self.assertEqual(
            list(frame.columns),
            [
                "Tumor",
                "neoplasm_histologic_grade",
                "neoplasm_histologic_grade__2",
                "IDH/1p19q Subtype",
                "IDH/1p19q Subtype__2",
            ],
        )
        self.assertEqual(
            next(frame.iterrows())[1]["neoplasm_histologic_grade__2"],
            "Grade II",
        )

    def test_remind_dictionary_and_reviewed_identifiers(self) -> None:
        self.assertEqual(
            CLINICAL.choose_subject_column(
                ["Case Number", "Age"], "ReMIND"
            ),
            "Case Number",
        )
        self.assertEqual(
            CLINICAL.choose_subject_column(
                ["unique_pt_id", "Course #"], "Brain-TR-GammaKnife"
            ),
            "unique_pt_id",
        )
        self.assertEqual(
            CLINICAL.official_subject_id_mapping("ReMIND", "1"),
            ("ReMIND-001", "dataset_prefix_zero_pad_3"),
        )
        self.assertEqual(
            CLINICAL.official_subject_id_mapping("Brain-TR-GammaKnife", "103.0"),
            ("GK_103", "dataset_prefix_zero_pad_3"),
        )
        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(Path(directory) / "remind.sqlite", replace=True)
            CLINICAL.insert_source(
                conn,
                source_id="official:remind",
                source_kind="tcia_clinical_download",
                short_title="ReMIND",
                source_signature_value="test",
            )
            frame = CLINICAL.SimpleFrame(
                ["Case Number", "Number associated with the case identifier"],
                [
                    {
                        "Case Number": "Age",
                        "Number associated with the case identifier": "Age at surgery",
                    },
                    {
                        "Case Number": "Histopathology",
                        "Number associated with the case identifier": "WHO tumor type",
                    },
                ],
            )
            inserted = CLINICAL.ingest_official_source_dictionary(
                conn,
                source_id="official:remind",
                short_title="ReMIND",
                table_name="clinical.xlsx::ReMIND Data Dictionary",
                frame=frame,
            )
            self.assertEqual(inserted, 3)
            fields = conn.execute(
                "SELECT field_name FROM clinical_source_dictionary ORDER BY rowid"
            ).fetchall()
            self.assertEqual(
                [row[0] for row in fields],
                ["Case Number", "Age", "Histopathology"],
            )
            conn.close()

    def test_brain_tr_gammaknife_course_and_lesion_observations(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(Path(directory) / "brain-tr.sqlite", replace=True)
            CLINICAL.insert_source(
                conn,
                source_id="official:brain-tr",
                source_kind="tcia_clinical_download",
                short_title="Brain-TR-GammaKnife",
                source_signature_value="test",
            )
            rows = [
                (
                    "clinical.xlsx::course_level",
                    {"unique_pt_id": "103", "Course #": "1"},
                    "radiotherapy_course",
                    "",
                ),
                (
                    "clinical.xlsx::lesion_level",
                    {
                        "unique_pt_id": "103",
                        "Treatment Course": "1",
                        "Lesion #": "2",
                        "mri_type": "stable",
                        "Lesion Name in NRRD files": "GK.103_1_LFrontal",
                    },
                    "lesion_followup_outcome",
                    "GK.103_1_LFrontal",
                ),
            ]
            for row_number, (table_name, values, _, _) in enumerate(rows, 2):
                CLINICAL.insert_row_and_facts(
                    conn,
                    source_id="official:brain-tr",
                    source_kind="tcia_clinical_download",
                    short_title="Brain-TR-GammaKnife",
                    subject_id="GK_103",
                    table_name=table_name,
                    row_number=row_number,
                    row=values,
                    facts=[],
                )
                self.assertEqual(
                    CLINICAL.ingest_brain_tr_gammaknife_observation(
                        conn,
                        source_id="official:brain-tr",
                        short_title="Brain-TR-GammaKnife",
                        subject_id="GK_103",
                        table_name=table_name,
                        row_number=row_number,
                        row=values,
                    ),
                    1,
                )
            observations = conn.execute(
                """SELECT observation_type, file_name
                   FROM clinical_longitudinal_observations
                   ORDER BY observation_type"""
            ).fetchall()
            self.assertEqual(
                [tuple(row) for row in observations],
                [(row[2], row[3]) for row in sorted(rows, key=lambda item: item[2])],
            )
            conn.close()

    def test_bcbm_scan_and_radiomics_rows_preserve_native_grain(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(
                Path(directory) / "bcbm.sqlite", replace=True
            )
            clinical_row = {
                "ID      ": "BCBM-RadioGenomics-76-0",
                "Age": "52",
                "Year": "2018",
                "Manufacturer": "GE MEDICAL SYSTEMS",
            }
            radiomics_row = {
                "FilenamePrefix": "BCBM-RadioGenomics-76-0",
                "Segmentation_Name": "mask_tumor",
                "original_shape_Elongation": "0.5",
            }
            for source_id in ("official:bcbm:clinical", "official:bcbm:radiomics"):
                CLINICAL.insert_source(
                    conn,
                    source_id=source_id,
                    source_kind="tcia_clinical_download",
                    short_title="BCBM-RadioGenomics",
                    source_signature_value="test",
                )
            CLINICAL.insert_row_and_facts(
                conn,
                source_id="official:bcbm:clinical",
                source_kind="tcia_clinical_download",
                short_title="BCBM-RadioGenomics",
                subject_id="BCBM-RadioGenomics-76",
                table_name="clinical.xlsx::Clinical+Genetics",
                row_number=2,
                row=clinical_row,
                facts=[],
            )
            CLINICAL.insert_row_and_facts(
                conn,
                source_id="official:bcbm:radiomics",
                source_kind="tcia_clinical_download",
                short_title="BCBM-RadioGenomics",
                subject_id="BCBM-RadioGenomics-76",
                table_name="radiomics.xlsx::merged_orig",
                row_number=2,
                row=radiomics_row,
                facts=[],
            )
            self.assertEqual(
                CLINICAL.ingest_bcbm_longitudinal_observation(
                    conn,
                    source_id="official:bcbm:clinical",
                    short_title="BCBM-RadioGenomics",
                    subject_id="BCBM-RadioGenomics-76",
                    table_name="clinical.xlsx::Clinical+Genetics",
                    row_number=2,
                    row=clinical_row,
                ),
                1,
            )
            self.assertEqual(
                CLINICAL.ingest_bcbm_longitudinal_observation(
                    conn,
                    source_id="official:bcbm:radiomics",
                    short_title="BCBM-RadioGenomics",
                    subject_id="BCBM-RadioGenomics-76",
                    table_name="radiomics.xlsx::merged_orig",
                    row_number=2,
                    row=radiomics_row,
                ),
                1,
            )
            observations = conn.execute(
                """SELECT observation_type, study_datetime, file_name
                   FROM clinical_longitudinal_observations
                   ORDER BY observation_type"""
            ).fetchall()
            self.assertEqual(
                [tuple(row) for row in observations],
                [
                    (
                        "scanner_clinical_scan",
                        "2018",
                        "BCBM-RadioGenomics-76-0_image_ss_n4.nii.gz",
                    ),
                    (
                        "segmentation_radiomics",
                        "",
                        "BCBM-RadioGenomics-76-0_mask_tumor.nii.gz",
                    ),
                ],
            )
            conn.close()

    def test_yale_longitudinal_ages_resolve_to_baseline_without_false_conflict(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(
                Path(directory) / "yale-age.sqlite", replace=True
            )
            CLINICAL.insert_source(
                conn,
                source_id="official:yale",
                source_kind="tcia_clinical_download",
                short_title="Yale-Brain-Mets-Longitudinal",
                source_signature_value="test",
            )
            for row_number, age in enumerate(("72", "71"), 2):
                CLINICAL.insert_row_and_facts(
                    conn,
                    source_id="official:yale",
                    source_kind="tcia_clinical_download",
                    short_title="Yale-Brain-Mets-Longitudinal",
                    subject_id="YG_TEST",
                    table_name="clinical.xlsx::Clinical_data",
                    row_number=row_number,
                    row={"patient_id": "YG_TEST", "age_at_Imaging (years)": age},
                    facts=[
                        ("age_at_imaging_years", age, "age_at_Imaging (years)", "years")
                    ],
                )
            CLINICAL.materialize_subjects(conn)
            subject = conn.execute(
                """SELECT age_at_imaging_years, conflict_count
                   FROM agent_clinical_all_subjects"""
            ).fetchone()
            self.assertEqual(tuple(subject), ("71", 0))
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM agent_clinical_conflicts").fetchone()[0],
                0,
            )
            conn.close()

    def test_yale_brain_mets_dictionary_and_longitudinal_columns_are_exposed(
        self,
    ) -> None:
        mappings = {
            "age_at_Imaging (years)": ("age_at_imaging_years", "years"),
        }
        for column, expected in mappings.items():
            self.assertEqual(
                (
                    CLINICAL.concept_for_source_column(
                        "Yale-Brain-Mets-Longitudinal", column
                    ),
                    CLINICAL.unit_for_source_column(
                        "Yale-Brain-Mets-Longitudinal", column
                    ),
                ),
                expected,
            )

        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(
                Path(directory) / "yale-dictionary.sqlite", replace=True
            )
            CLINICAL.insert_source(
                conn,
                source_id="official:yale",
                source_kind="tcia_clinical_download",
                short_title="Yale-Brain-Mets-Longitudinal",
                source_signature_value="test",
            )
            frame = CLINICAL.SimpleFrame(
                ["Data Collection Name", "Data Descriptor /Metadata Name"],
                [
                    {
                        "Data Collection Name": "Patient ID",
                        "Data Descriptor /Metadata Name": "Patient Identification Number",
                    },
                    {
                        "Data Collection Name": "Study-Datetime",
                        "Data Descriptor /Metadata Name": "Anonymized Study Date and Time",
                    },
                    {
                        "Data Collection Name": "Age at Study",
                        "Data Descriptor /Metadata Name": "Age at Imaging",
                    },
                    {
                        "Data Collection Name": "Sex",
                        "Data Descriptor /Metadata Name": "Sex at Birth",
                    },
                ],
            )
            inserted = CLINICAL.ingest_official_source_dictionary(
                conn,
                source_id="official:yale",
                short_title="Yale-Brain-Mets-Longitudinal",
                table_name="clinical.xlsx::Data Dictionary",
                frame=frame,
            )
            self.assertEqual(inserted, 4)
            rows = conn.execute(
                """SELECT field_name, field_description
                   FROM agent_clinical_source_dictionary
                   ORDER BY field_name"""
            ).fetchall()
            self.assertEqual(
                [tuple(row) for row in rows],
                [
                    ("age_at_Imaging (years)", "Age at Imaging"),
                    ("patient_id", "Patient Identification Number"),
                    ("sex", "Sex at Birth"),
                    ("study_datetime", "Anonymized Study Date and Time"),
                ],
            )
            CLINICAL.insert_row_and_facts(
                conn,
                source_id="official:yale",
                source_kind="tcia_clinical_download",
                short_title="Yale-Brain-Mets-Longitudinal",
                subject_id="YG_TEST",
                table_name="clinical.xlsx::image_acquisition_parameters",
                row_number=2,
                row={
                    "patient_id": "YG_TEST",
                    "study_datetime": "2020-01-02_03-04-05",
                    "file_name": "YG_TEST_FLAIR.nii.gz",
                    "sequence_class": "FLAIR",
                    "slice_thickness (mm)": "5",
                },
                facts=[],
            )
            inserted_observation = CLINICAL.ingest_yale_longitudinal_observation(
                conn,
                source_id="official:yale",
                short_title="Yale-Brain-Mets-Longitudinal",
                subject_id="YG_TEST",
                table_name="clinical.xlsx::image_acquisition_parameters",
                row_number=2,
                row={
                    "patient_id": "YG_TEST",
                    "study_datetime": "2020-01-02_03-04-05",
                    "file_name": "YG_TEST_FLAIR.nii.gz",
                    "sequence_class": "FLAIR",
                    "slice_thickness (mm)": "5",
                },
            )
            self.assertEqual(inserted_observation, 1)
            observation = conn.execute(
                """SELECT observation_type, study_datetime, file_name,
                          sequence_class, slice_thickness_mm
                   FROM agent_clinical_longitudinal_observations"""
            ).fetchone()
            self.assertEqual(
                tuple(observation),
                (
                    "image_acquisition",
                    "2020-01-02_03-04-05",
                    "YG_TEST_FLAIR.nii.gz",
                    "FLAIR",
                    "5",
                ),
            )
            conn.close()

    def test_reviewed_bare_id_mappings_are_dataset_scoped_and_auditable(
        self,
    ) -> None:
        self.assertIsNone(CLINICAL.choose_subject_column(["ID", "Age"]))
        for short_title in (
            "HEAD-NECK-RADIOMICS-HN1",
            "TOMPEI-CMMD",
            "UCSD-PTGBM",
            "UCSD-VS-Longitudinal",
            "UCSF-PDGM",
            "UPENN-GBM",
            "BCBM-RadioGenomics",
        ):
            self.assertEqual(
                CLINICAL.choose_subject_column(["ID", "Age"], short_title),
                "ID",
            )
        self.assertEqual(
            CLINICAL.choose_subject_column(
                ["ID1", "classification"], "TOMPEI-CMMD"
            ),
            "ID1",
        )

        mappings = {
            ("UCSF-PDGM", "UCSF-PDGM-004"): (
                "UCSF-PDGM-0004",
                "zero_pad_4_strip_followup_suffix",
            ),
            ("UCSF-PDGM", "UCSF-PDGM-0391_FU016d"): (
                "UCSF-PDGM-0391",
                "zero_pad_4_strip_followup_suffix",
            ),
            ("UPENN-GBM", "UPENN-GBM-00001_11"): (
                "UPENN-GBM-00001",
                "strip_scan_suffix",
            ),
            ("UCSD-PTGBM", "UCSD-PTGBM-0001_02"): (
                "UCSD-PTGBM-0001",
                "strip_scan_suffix",
            ),
            ("UCSD-VS-Longitudinal", "VS_0001_03"): (
                "VS_0001",
                "strip_visit_suffix",
            ),
            ("HEAD-NECK-RADIOMICS-HN1", "HN1004"): (
                "HN1004",
                "dataset_specific_exact_id",
            ),
            ("BCBM-RadioGenomics", "BCBM-RadioGenomics-76-0"): (
                "BCBM-RadioGenomics-76",
                "strip_scan_suffix",
            ),
        }
        for (short_title, source_id), expected in mappings.items():
            self.assertEqual(
                CLINICAL.official_subject_id_mapping(short_title, source_id),
                expected,
            )

        self.assertEqual(
            CLINICAL.concept_for_source_column("UCSF-PDGM", "Age at MRI"),
            "age_at_imaging_years",
        )
        self.assertEqual(
            CLINICAL.concept_for_source_column(
                "UPENN-GBM", "Survival_from_surgery_days_UPDATED"
            ),
            "overall_survival_days",
        )

    def test_official_scan_id_ingest_preserves_raw_id_and_mapping_provenance(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(
                Path(directory) / "clinical.sqlite", replace=True
            )
            source_row = conn.execute(
                """SELECT 'UPENN-GBM' AS short_title,
                          'Collection' AS dataset_type,
                          'test' AS download_id,
                          'Clinical Data' AS download_title,
                          'https://example.test/upenn.csv' AS download_url,
                          '2026-08-07' AS date_updated,
                          '[\"CSV\"]' AS file_types,
                          '[\"Clinical Data\"]' AS download_types,
                          '[\"Demographic\"]' AS data_types,
                          'open' AS access_level,
                          0 AS controlled_access"""
            ).fetchone()
            csv_bytes = (
                "ID,Gender,Age_at_scan_years,MGMT\n"
                "UPENN-GBM-00001_11,F,63,Methylated\n"
                "UPENN-GBM-00001_21,F,64,Methylated\n"
            ).encode("utf-8")
            rows, subjects = CLINICAL.ingest_official_bytes(
                conn,
                source_row,
                source_id="tcia-download:upenn:test",
                signature="test",
                data=csv_bytes,
            )
            self.assertEqual((rows, subjects), (2, 1))
            stored = conn.execute(
                """SELECT subject_id, row_json FROM clinical_rows
                   ORDER BY row_number LIMIT 1"""
            ).fetchone()
            self.assertEqual(stored["subject_id"], "UPENN-GBM-00001")
            self.assertEqual(
                json.loads(stored["row_json"])["ID"],
                "UPENN-GBM-00001_11",
            )
            fact = conn.execute(
                """SELECT f.provenance_json FROM clinical_facts f
                   JOIN clinical_rows r USING (source_row_id)
                   WHERE f.concept = 'age_at_imaging_years'
                   ORDER BY r.row_number LIMIT 1"""
            ).fetchone()
            provenance = json.loads(fact["provenance_json"])
            self.assertEqual(
                provenance["source_subject_id"], "UPENN-GBM-00001_11"
            )
            self.assertEqual(
                provenance["subject_id_mapping_method"], "strip_scan_suffix"
            )
            conn.close()

    def test_reviewed_official_cohort_promotes_only_exact_published_count(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot = root / "snapshot.sqlite"
            snapshot_conn = sqlite3.connect(snapshot)
            snapshot_conn.execute(
                """CREATE TABLE agent_datasets (
                       short_title TEXT, subjects TEXT, hidden INTEGER,
                       dataset_type TEXT
                   )"""
            )
            snapshot_conn.execute(
                """INSERT INTO agent_datasets VALUES
                   ('UCSD-VS-Longitudinal', '2', 0, 'Collection')"""
            )
            snapshot_conn.commit()
            snapshot_conn.close()

            conn = CLINICAL.init_db(root / "clinical.sqlite", replace=True)
            CLINICAL.insert_source(
                conn,
                source_id="official:vs",
                source_kind="tcia_clinical_download",
                short_title="UCSD-VS-Longitudinal",
                source_signature_value="test",
            )
            for row_number, subject_id in enumerate(("VS_0001", "VS_0002"), 1):
                CLINICAL.insert_row_and_facts(
                    conn,
                    source_id="official:vs",
                    source_kind="tcia_clinical_download",
                    short_title="UCSD-VS-Longitudinal",
                    subject_id=subject_id,
                    table_name="clinical.tsv",
                    row_number=row_number,
                    row={"ID": f"{subject_id}_01"},
                    facts=[("sex_at_birth", "F", "Sex at birth", None)],
                )
            result = CLINICAL.promote_reviewed_official_id_cohorts(
                conn, snapshot
            )["UCSD-VS-Longitudinal"]
            self.assertEqual(result["status"], "promoted")
            self.assertEqual(result["promoted_imaging_subjects"], 2)
            self.assertEqual(
                conn.execute(
                    """SELECT COUNT(*) FROM clinical_rows
                       WHERE has_imaging = 1"""
                ).fetchone()[0],
                2,
            )
            conn.close()

    def test_tompei_package_crosswalk_promotes_only_package_ids(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot = root / "snapshot.sqlite"
            snapshot_conn = sqlite3.connect(snapshot)
            snapshot_conn.executescript(
                """
                CREATE TABLE agent_datasets (
                    short_title TEXT, subjects TEXT, hidden INTEGER,
                    dataset_type TEXT
                );
                INSERT INTO agent_datasets VALUES
                    ('TOMPEI-CMMD', '3', 0, 'Analysis Result');
                CREATE TABLE agent_current_downloads (
                    short_title TEXT, hidden INTEGER, download_id TEXT,
                    download_url TEXT, subjects TEXT, file_types TEXT,
                    data_types TEXT
                );
                INSERT INTO agent_current_downloads VALUES
                    ('TOMPEI-CMMD', 0, 'package',
                     'https://example.test/tompei.zip', '3',
                     '["ZIP","JSON"]', '["Segmentation"]');
                """
            )
            snapshot_conn.close()

            conn = CLINICAL.init_db(root / "clinical.sqlite", replace=True)
            CLINICAL.insert_source(
                conn,
                source_id="official:tompei",
                source_kind="tcia_clinical_download",
                short_title="TOMPEI-CMMD",
                source_signature_value="test",
            )
            for row_number, subject_id in enumerate(
                ("D1-0001", "D1-0002", "D2-0001", "D2-0002"), 1
            ):
                CLINICAL.insert_row_and_facts(
                    conn,
                    source_id="official:tompei",
                    source_kind="tcia_clinical_download",
                    short_title="TOMPEI-CMMD",
                    subject_id=subject_id,
                    table_name="clinical.xlsx",
                    row_number=row_number,
                    row={"ID": subject_id},
                    facts=[("screening_result", "Benign", "classification", None)],
                )
            archive_bytes = io.BytesIO()
            with zipfile.ZipFile(archive_bytes, "w") as archive:
                for subject_id in ("D1-0001", "D1-0002", "D2-0001"):
                    archive.writestr(
                        f"TOMPEI/{subject_id}_MLO_L_AnnotationFile.json",
                        "{}",
                    )
            original_fetch = CLINICAL.fetch_url
            CLINICAL.fetch_url = lambda *args, **kwargs: archive_bytes.getvalue()
            try:
                result = CLINICAL.promote_tompei_cmmd_package_cohort(
                    conn,
                    snapshot,
                    no_fetch=False,
                    timeout=5,
                    max_bytes=1_000_000,
                )
            finally:
                CLINICAL.fetch_url = original_fetch
            self.assertEqual(result["status"], "promoted")
            self.assertEqual(result["package_subjects"], 3)
            self.assertEqual(result["clinical_ids_outside_package"], 1)
            self.assertEqual(result["promoted_imaging_subjects"], 3)
            conn.close()

    def test_tcga_breast_result_prefers_full_bcr_patient_barcode(self) -> None:
        self.assertEqual(
            CLINICAL.choose_subject_column(
                ["patient_id", "bcr_patient_barcode", "vital_status"],
                "TCGA-Breast-Radiogenomics",
            ),
            "bcr_patient_barcode",
        )

    def test_tcga_breast_cohort_is_exact_feature_assay_intersection(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot = root / "snapshot.sqlite"
            with sqlite3.connect(snapshot) as source:
                source.execute(
                    """CREATE TABLE agent_datasets (
                       hidden INTEGER, short_title TEXT, subjects INTEGER)"""
                )
                source.execute(
                    "INSERT INTO agent_datasets VALUES (0, 'TCGA-Breast-Radiogenomics', 84)"
                )
            conn = CLINICAL.init_db(root / "clinical.sqlite", replace=True)
            CLINICAL.insert_source(
                conn,
                source_id="official:breast",
                source_kind="tcia_clinical_download",
                short_title="TCGA-Breast-Radiogenomics",
                source_signature_value="test",
            )
            cohort = [f"TCGA-AA-{number:04d}" for number in range(84)]
            feature_only = [f"TCGA-BB-{number:04d}" for number in range(7)]
            assay_only = [f"TCGA-CC-{number:04d}" for number in range(16)]
            for row_number, subject_id in enumerate(cohort, 1):
                CLINICAL.insert_row_and_facts(
                    conn,
                    source_id="official:breast",
                    source_kind="tcia_clinical_download",
                    short_title="TCGA-Breast-Radiogenomics",
                    subject_id=subject_id,
                    table_name="clinical.xls",
                    row_number=row_number,
                    row={"bcr_patient_barcode": subject_id},
                    facts=[("race", "Unknown", "race", None)],
                )
            original_read_tables = CLINICAL.read_tables

            def fake_read_tables(data, name, **kwargs):
                if "91cases" in name:
                    return [
                        (
                            "features",
                            CLINICAL.SimpleFrame(
                                ["Lesion Name"],
                                [
                                    {"Lesion Name": f"{subject_id}-1.les"}
                                    for subject_id in cohort + feature_only
                                ],
                            ),
                        )
                    ]
                return [
                    (
                        "assays",
                        CLINICAL.SimpleFrame(
                            ["CLID"],
                            [{"CLID": subject_id} for subject_id in cohort + assay_only],
                        ),
                    )
                ]

            CLINICAL.read_tables = fake_read_tables
            try:
                result = CLINICAL.promote_tcga_breast_radiogenomics_cohort(
                    conn,
                    snapshot,
                    no_fetch=False,
                    timeout=5,
                    max_bytes=10_000,
                    fetcher=lambda *args, **kwargs: b"fixture",
                )
            finally:
                CLINICAL.read_tables = original_read_tables
            self.assertEqual(result["status"], "promoted")
            self.assertEqual(result["feature_subjects"], 91)
            self.assertEqual(result["assay_subjects"], 100)
            self.assertEqual(result["cohort_subjects"], 84)
            self.assertEqual(
                conn.execute(
                    """SELECT COUNT(*) FROM clinical_imaging_subjects
                       WHERE short_title = 'TCGA-Breast-Radiogenomics'"""
                ).fetchone()[0],
                84,
            )
            conn.close()

    def test_cda_unchanged_release_reuses_previous_sources(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            previous_path = root / "previous.sqlite"
            previous = CLINICAL.init_db(previous_path, replace=True)
            rows = [
                {
                    "data_source": "CDA",
                    "data_source_version": "test",
                    "data_source_extraction_date": "2026-01-01",
                    "cda_table": "subject",
                    "cda_column": "race",
                }
            ]
            fingerprint = CLINICAL.cda_release_fingerprint(rows)
            CLINICAL.insert_meta(previous, "schema_version", CLINICAL.SCHEMA_VERSION)
            CLINICAL.insert_meta(previous, "cda_release_fingerprint", fingerprint)
            CLINICAL.insert_source(
                previous,
                source_id="cda:tcgakirc",
                source_kind="cda",
                short_title="TCGA-KIRC",
                source_signature_value=fingerprint,
            )
            CLINICAL.insert_row_and_facts(
                previous,
                source_id="cda:tcgakirc",
                source_kind="cda",
                short_title="TCGA-KIRC",
                subject_id="TCGA-BP-4161",
                table_name="cda.subject",
                row_number=1,
                row={"race": "White"},
                facts=[("race", "White", "race", None)],
                has_imaging=True,
            )
            previous.commit()
            previous.close()

            class FakeCDA:
                @staticmethod
                def release_metadata():
                    return rows

                @staticmethod
                def get_subject_data(**kwargs):
                    raise AssertionError("unchanged release must not be harvested")

            conn = CLINICAL.init_db(root / "current.sqlite", replace=True)
            result = CLINICAL.ingest_cda_clinical(
                conn,
                allowed_short_titles={"TCGA-KIRC"},
                previous_db=previous_path,
                refresh=False,
                no_fetch=False,
                batch_size=100,
                client=FakeCDA(),
            )
            self.assertEqual(result["status"], "reused_unchanged_release")
            self.assertEqual(result["sources_reused"], 1)
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM clinical_facts WHERE source_kind='cda'"
                ).fetchone()[0],
                1,
            )
            conn.close()

    def test_cda_release_metadata_retries_cryptic_client_failure(self) -> None:
        release_rows = [
            {
                "data_source": "CDA",
                "data_source_version": "test",
                "data_source_extraction_date": "2026-01-01",
                "cda_table": "subject",
                "cda_column": "race",
            }
        ]

        class FakeCDA:
            calls = 0

            @classmethod
            def release_metadata(cls):
                cls.calls += 1
                if cls.calls == 1:
                    raise KeyError("result")
                return release_rows

        original_delays = CLINICAL.CDA_RETRY_DELAYS_SECONDS
        CLINICAL.CDA_RETRY_DELAYS_SECONDS = (0, 0)
        try:
            with tempfile.TemporaryDirectory() as directory:
                conn = CLINICAL.init_db(
                    Path(directory) / "clinical.sqlite", replace=True
                )
                result = CLINICAL.ingest_cda_clinical(
                    conn,
                    allowed_short_titles=set(),
                    previous_db=None,
                    refresh=False,
                    no_fetch=False,
                    batch_size=100,
                    client=FakeCDA(),
                )
                conn.close()
        finally:
            CLINICAL.CDA_RETRY_DELAYS_SECONDS = original_delays
        self.assertEqual(FakeCDA.calls, 2)
        self.assertEqual(result["status"], "no_candidates")

    def test_cda_release_metadata_failure_has_actionable_context(self) -> None:
        class FakeCDA:
            calls = 0

            @classmethod
            def release_metadata(cls):
                cls.calls += 1
                raise KeyError("result")

        original_delays = CLINICAL.CDA_RETRY_DELAYS_SECONDS
        CLINICAL.CDA_RETRY_DELAYS_SECONDS = (0, 0)
        try:
            with tempfile.TemporaryDirectory() as directory:
                conn = CLINICAL.init_db(
                    Path(directory) / "clinical.sqlite", replace=True
                )
                with self.assertRaisesRegex(
                    RuntimeError,
                    "CDA release metadata failed after 3 attempts: KeyError",
                ):
                    CLINICAL.ingest_cda_clinical(
                        conn,
                        allowed_short_titles=set(),
                        previous_db=None,
                        refresh=False,
                        no_fetch=False,
                        batch_size=100,
                        client=FakeCDA(),
                    )
                conn.close()
        finally:
            CLINICAL.CDA_RETRY_DELAYS_SECONDS = original_delays
        self.assertEqual(FakeCDA.calls, 3)

    def test_cda_refresh_failure_records_hash_bound_fallback_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            previous_path = root / "previous.sqlite"
            previous = CLINICAL.init_db(previous_path, replace=True)
            fingerprint = "a" * 64
            CLINICAL.insert_meta(previous, "schema_version", CLINICAL.SCHEMA_VERSION)
            CLINICAL.insert_meta(previous, "created_at", "2026-09-14T12:00:00+00:00")
            CLINICAL.insert_meta(previous, "cda_release_fingerprint", fingerprint)
            CLINICAL.insert_meta(
                previous,
                "cda_clinical_result",
                {"status": "loaded", "release_fingerprint": fingerprint},
            )
            CLINICAL.insert_source(
                previous,
                source_id="cda:tcgakirc",
                source_kind="cda",
                short_title="TCGA-KIRC",
                source_signature_value=fingerprint,
            )
            previous.commit()
            previous.close()
            expected_sha256 = CLINICAL.file_sha256(previous_path)

            class FailingCDA:
                @staticmethod
                def release_metadata():
                    raise RuntimeError("service unavailable")

            current = CLINICAL.init_db(root / "current.sqlite", replace=True)
            original_delays = CLINICAL.CDA_RETRY_DELAYS_SECONDS
            CLINICAL.CDA_RETRY_DELAYS_SECONDS = (0, 0)
            try:
                result = CLINICAL.ingest_cda_clinical(
                    current,
                    allowed_short_titles={"TCGA-KIRC"},
                    previous_db=previous_path,
                    refresh=False,
                    no_fetch=False,
                    batch_size=100,
                    client=FailingCDA(),
                )
            finally:
                CLINICAL.CDA_RETRY_DELAYS_SECONDS = original_delays
                current.close()
            self.assertEqual(result["status"], "reused_after_refresh_failure")
            self.assertEqual(
                result["fallback_provenance"],
                {
                    "last_successful_at_utc": "2026-09-14T12:00:00+00:00",
                    "prior_artifact_sha256": expected_sha256,
                    "source_fingerprint": fingerprint,
                },
            )

    def test_cda_probe_exercises_release_and_subject_endpoints(self) -> None:
        release_rows = [
            {
                "data_source": "CDA",
                "data_source_version": "test",
                "data_source_extraction_date": "2026-01-01",
                "cda_table": "subject",
                "cda_column": "race",
            }
        ]

        class FakeCDA:
            @staticmethod
            def release_metadata():
                return release_rows

            @staticmethod
            def get_subject_data(**kwargs):
                self.assertIn("match_from_file", kwargs)
                return CLINICAL.SimpleFrame(
                    ["subject_id"], [{"subject_id": "TCGA.TCGA-BP-4161"}]
                )

        result = CLINICAL.probe_cda(FakeCDA())
        self.assertTrue(result["ok"])
        self.assertEqual(result["subject_rows"], 1)
        self.assertEqual(result["release_summary"][0]["version"], "test")

    def test_native_cda_harvest_maps_exact_tcga_subject(self) -> None:
        release_rows = [
            {
                "data_source": "CDA",
                "data_source_version": "test",
                "data_source_extraction_date": "2026-01-01",
                "cda_table": "subject",
                "cda_column": "race",
            }
        ]

        class FakeCDA:
            @staticmethod
            def release_metadata():
                return release_rows

            @staticmethod
            def get_subject_data(**kwargs):
                return CLINICAL.SimpleFrame(
                    [
                        "subject_id",
                        "race",
                        "ethnicity",
                        "observation_data",
                        "treatment_data",
                    ],
                    [
                        {
                            "subject_id": "TCGA.TCGA-BP-4161",
                            "race": "White",
                            "ethnicity": "Not Hispanic or Latino",
                            "observation_data": "nested",
                            "treatment_data": "nested",
                        }
                    ],
                )

            @staticmethod
            def expand_subject_results(frame, column):
                if column == "observation_data":
                    return CLINICAL.SimpleFrame(
                        ["subject_id", "data_source", "diagnosis", "stage", "sex"],
                        [
                            {
                                "subject_id": "TCGA.TCGA-BP-4161",
                                "data_source": "GDC",
                                "diagnosis": "Clear cell adenocarcinoma",
                                "stage": "Stage I",
                                "sex": "male",
                            }
                        ],
                    )
                return CLINICAL.SimpleFrame(
                    ["subject_id", "data_source", "therapeutic_agent", "treatment_type"],
                    [
                        {
                            "subject_id": "TCGA.TCGA-BP-4161",
                            "data_source": "GDC",
                            "therapeutic_agent": "Sunitinib",
                            "treatment_type": "Targeted Molecular Therapy",
                        }
                    ],
                )

        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(Path(directory) / "clinical.sqlite", replace=True)
            conn.execute(
                """INSERT INTO clinical_imaging_subjects VALUES
                   ('tcgakirc:tcga-bp-4161', 'TCGA-KIRC',
                    'TCGA-BP-4161', 'idc_index')"""
            )
            result = CLINICAL.ingest_cda_clinical(
                conn,
                allowed_short_titles={"TCGA-KIRC"},
                previous_db=None,
                refresh=False,
                no_fetch=False,
                batch_size=100,
                client=FakeCDA(),
            )
            self.assertEqual(result["status"], "loaded")
            self.assertEqual(result["matched_cda_subjects"], 1)
            facts = dict(
                conn.execute(
                    """SELECT concept, value_text FROM clinical_facts
                       WHERE short_title='TCGA-KIRC'"""
                )
            )
            self.assertEqual(facts["primary_diagnosis"], "Clear cell adenocarcinoma")
            self.assertEqual(facts["therapeutic_agent"], "Sunitinib")
            conn.close()

    def test_cda_identity_map_is_bounded_to_tcga_cptac_and_cmb(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(
                Path(directory) / "clinical.sqlite", replace=True
            )
            conn.executemany(
                "INSERT INTO clinical_imaging_subjects VALUES (?, ?, ?, 'idc_index')",
                [
                    ("tcga:one", "TCGA-KIRC", "TCGA-BP-4161"),
                    ("cptac:one", "CPTAC-GBM", "C3L-00016"),
                    ("cmb:one", "CMB-AML", "MSB-01723"),
                    ("other:one", "OTHER", "PATIENT-1"),
                ],
            )
            identities = CLINICAL.cda_identity_map(conn)
            self.assertEqual(
                set(identities),
                {"tcga-bp-4161", "c3l-00016", "msb-01723"},
            )
            self.assertEqual(
                identities["c3l-00016"], [("CPTAC-GBM", "C3L-00016")]
            )
            conn.close()

    def test_cda_row_identity_is_independent_of_api_order(self) -> None:
        rows = [
            {
                "subject_id": "TCIA-RADIOLOGY.C3L-00016",
                "data_source": "IDC",
                "diagnosis": "Glioblastoma",
            },
            {
                "subject_id": "TCIA-RADIOLOGY.C3L-00016",
                "data_source": "GC",
                "diagnosis": "Glioblastoma",
            },
        ]
        forward = CLINICAL.stable_cda_rows(rows, "cda.observation")
        reverse = CLINICAL.stable_cda_rows(reversed(rows), "cda.observation")
        self.assertEqual(
            [(row["data_source"], identity) for row, identity in forward],
            [(row["data_source"], identity) for row, identity in reverse],
        )

    def test_nlst_harmonizes_no_cancer_and_icdo_codes_without_losing_raw_values(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(
                Path(directory) / "nlst.sqlite", replace=True
            )
            CLINICAL.insert_source(
                conn,
                source_id="idc-clinical:nlst:nlst_prsn",
                source_kind="idc_clinical",
                short_title="NLST",
                source_signature_value="nlst-test",
                source_url="https://example.test/nlst-dictionary",
            )
            CLINICAL.insert_row_and_facts(
                conn,
                source_id="idc-clinical:nlst:nlst_prsn",
                source_kind="idc_clinical",
                short_title="NLST",
                subject_id="NO-CANCER",
                table_name="nlst_prsn",
                row_number=2,
                row={"dicom_patient_id": "NO-CANCER", "can_scr": "0"},
                facts=[],
                has_imaging=True,
            )
            CLINICAL.insert_row_and_facts(
                conn,
                source_id="idc-clinical:nlst:nlst_prsn",
                source_kind="idc_clinical",
                short_title="NLST",
                subject_id="CANCER",
                table_name="nlst_prsn",
                row_number=3,
                row={"dicom_patient_id": "CANCER", "can_scr": "1"},
                facts=[],
                has_imaging=True,
            )
            CLINICAL.insert_row_and_facts(
                conn,
                source_id="idc-clinical:nlst:nlst_prsn",
                source_kind="idc_clinical",
                short_title="NLST",
                subject_id="CANCER",
                table_name="nlst_canc",
                row_number=2,
                row={
                    "dicom_patient_id": "CANCER",
                    "de_type": "8250",
                    "lc_morph": "8250",
                    "lc_topog": "C34.1",
                },
                facts=[
                    ("primary_diagnosis", "8250", "de_type", None),
                    ("primary_diagnosis", "8250", "lc_morph", None),
                    ("primary_site", "C34.1", "lc_topog", None),
                ],
                has_imaging=True,
            )

            result = CLINICAL.harmonize_nlst_clinical_facts(conn)
            self.assertEqual(result["morphology_facts_mapped"], 2)
            self.assertEqual(result["topography_facts_mapped"], 1)
            self.assertEqual(result["screening_result_facts"], 2)
            self.assertEqual(result["non_cancer_diagnosis_facts"], 1)
            CLINICAL.materialize_clinical_qc(conn)
            CLINICAL.materialize_subjects(conn)

            no_cancer = conn.execute(
                """SELECT primary_diagnosis, primary_site, screening_result
                   FROM agent_clinical_subjects
                   WHERE short_title='NLST' AND subject_id='NO-CANCER'"""
            ).fetchone()
            self.assertEqual(tuple(no_cancer), ("Non-Cancer", None, "No Cancer"))
            cancer = conn.execute(
                """SELECT primary_diagnosis, primary_site, screening_result,
                          conflict_count
                   FROM agent_clinical_subjects
                   WHERE short_title='NLST' AND subject_id='CANCER'"""
            ).fetchone()
            self.assertEqual(
                tuple(cancer),
                (
                    "Lepidic adenocarcinoma",
                    "Upper lobe of lung",
                    "Positive Screen",
                    0,
                ),
            )
            raw_and_resolved = conn.execute(
                """SELECT value_text, value_resolved
                   FROM agent_clinical_facts
                   WHERE short_title='NLST' AND subject_id='CANCER'
                     AND concept='primary_diagnosis'
                   ORDER BY original_column"""
            ).fetchall()
            self.assertEqual(
                [tuple(row) for row in raw_and_resolved],
                [
                    ("8250", "Lepidic adenocarcinoma"),
                    ("8250", "Lepidic adenocarcinoma"),
                ],
            )
            conn.close()

    def test_nlst_maps_every_observed_icdo_morphology_code(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(Path(directory) / "nlst.sqlite", replace=True)
            CLINICAL.insert_source(
                conn,
                source_id="idc-clinical:nlst:nlst_canc",
                source_kind="idc_clinical",
                short_title="NLST",
                source_signature_value="nlst-all-codes",
            )
            for row_number, code in enumerate(
                CLINICAL.NLST_ICDO3_MORPHOLOGY_LABELS, start=1
            ):
                CLINICAL.insert_row_and_facts(
                    conn,
                    source_id="idc-clinical:nlst:nlst_canc",
                    source_kind="idc_clinical",
                    short_title="NLST",
                    subject_id=f"NLST-{row_number}",
                    table_name="nlst_canc",
                    row_number=row_number,
                    row={"dicom_patient_id": f"NLST-{row_number}", "de_type": code},
                    facts=[("primary_diagnosis", code, "de_type", None)],
                    has_imaging=True,
                )

            result = CLINICAL.harmonize_nlst_clinical_facts(conn)
            self.assertEqual(
                result["morphology_facts_mapped"],
                len(CLINICAL.NLST_ICDO3_MORPHOLOGY_LABELS),
            )
            mapped = dict(
                conn.execute(
                    """SELECT value_text, value_resolved FROM clinical_facts
                       WHERE short_title='NLST'
                         AND concept='primary_diagnosis'"""
                )
            )
            self.assertEqual(mapped, CLINICAL.NLST_ICDO3_MORPHOLOGY_LABELS)
            conn.close()

    def test_low_risk_dataset_labels_preserve_raw_values(self) -> None:
        cases = (
            ("FDG-PET-CT-Lesions", "diagnosis", "lung_cancer", "Lung Cancer"),
            (
                "NSCLC-Radiomics",
                "histology",
                "nos",
                "Non-small Cell Lung Cancer, NOS",
            ),
            (
                "HNSCC",
                "Cancer subsite of origin",
                "CUP",
                "Unknown Primary Site (CUP)",
            ),
            (
                "Head-Neck-PET-CT",
                "Primary site",
                "unknown",
                "Unknown Primary Site",
            ),
            ("VAREPOP-APOLLO", "Disease Site", "THYMOMA", "Thymus Gland"),
        )
        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(Path(directory) / "clinical.sqlite", replace=True)
            for row_number, (dataset, column, raw, _resolved) in enumerate(
                cases, start=1
            ):
                concept = (
                    "primary_diagnosis"
                    if dataset in {"FDG-PET-CT-Lesions", "NSCLC-Radiomics"}
                    else "primary_site"
                )
                source_id = f"test:{row_number}"
                CLINICAL.insert_source(
                    conn,
                    source_id=source_id,
                    source_kind="idc_clinical",
                    short_title=dataset,
                    source_signature_value=source_id,
                )
                CLINICAL.insert_row_and_facts(
                    conn,
                    source_id=source_id,
                    source_kind="idc_clinical",
                    short_title=dataset,
                    subject_id=f"SUB-{row_number}",
                    table_name="clinical",
                    row_number=row_number,
                    row={"subject_id": f"SUB-{row_number}", column: raw},
                    facts=[(concept, raw, column, None)],
                    has_imaging=True,
                )

            result = CLINICAL.harmonize_low_risk_dataset_facts(conn)
            self.assertEqual(result["dataset_value_labels_mapped"], len(cases))
            rows = conn.execute(
                """SELECT short_title, value_text, value_resolved
                   FROM clinical_facts ORDER BY source_id"""
            ).fetchall()
            self.assertEqual(
                [(row[0], row[1], row[2]) for row in rows],
                [(dataset, raw, resolved) for dataset, _column, raw, resolved in cases],
            )
            conn.close()

    def test_hcc_pathology_becomes_grade_before_wordpress_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot = root / "snapshot.sqlite"
            snapshot_conn = sqlite3.connect(snapshot)
            snapshot_conn.executescript(
                """
                CREATE TABLE agent_datasets (
                    short_title TEXT, title TEXT, link TEXT, date_updated TEXT,
                    dataset_type TEXT, hidden INTEGER, cancer_types TEXT,
                    cancer_locations TEXT, summary TEXT, abstract TEXT,
                    detailed_description TEXT
                );
                INSERT INTO agent_datasets VALUES
                    ('HCC-TACE-Seg', 'HCC TACE Segmentation', '', '2026-01-01',
                     'Collection', 0, 'Hepatocellular carcinoma', 'Liver',
                     '', '', '');
                """
            )
            snapshot_conn.close()
            conn = CLINICAL.init_db(root / "clinical.sqlite", replace=True)
            CLINICAL.insert_source(
                conn,
                source_id="official:hcc",
                source_kind="tcia_clinical_download",
                short_title="HCC-TACE-Seg",
                source_signature_value="hcc-test",
            )
            conn.execute(
                """INSERT INTO clinical_imaging_subjects VALUES
                   ('hcctaceseg:hcc-1', 'HCC-TACE-Seg', 'HCC-1', 'test')"""
            )
            CLINICAL.insert_row_and_facts(
                conn,
                source_id="official:hcc",
                source_kind="tcia_clinical_download",
                short_title="HCC-TACE-Seg",
                subject_id="HCC-1",
                table_name="clinical.csv",
                row_number=1,
                row={"PatientID": "HCC-1", "Pathology": "Well differentiated"},
                facts=[
                    (
                        "primary_diagnosis",
                        "Well differentiated",
                        "Pathology",
                        None,
                    )
                ],
                has_imaging=True,
            )

            stale_fact_id = conn.execute(
                "SELECT fact_id FROM clinical_facts"
            ).fetchone()[0]
            source_row_id = conn.execute(
                "SELECT source_row_id FROM clinical_facts"
            ).fetchone()[0]
            CLINICAL.insert_qc_finding(
                conn,
                rule_id="legacy_hcc_reference",
                severity="info",
                disposition="auto_normalize",
                short_title="HCC-TACE-Seg",
                subject_id="HCC-1",
                source_id="official:hcc",
                source_row_id=source_row_id,
                fact_id=stale_fact_id,
                concept="primary_diagnosis",
                original_value="Well differentiated",
                resolved_value="Well differentiated",
                message="Legacy dependent reference",
            )
            CLINICAL.harmonize_low_risk_dataset_facts(conn)
            first = conn.execute(
                """SELECT fact_id, source_row_id, concept, value_normalized,
                          provenance_json
                   FROM clinical_facts"""
            ).fetchone()
            expected_fact_id = CLINICAL.stable_id(
                first[1], "grade", "well differentiated", "Pathology"
            )
            self.assertNotEqual(stale_fact_id, expected_fact_id)
            self.assertEqual(first[0], expected_fact_id)
            self.assertEqual(first[2:4], ("grade", "well differentiated"))
            self.assertEqual(
                json.loads(first[4])["harmonization"]["original_concept"],
                "primary_diagnosis",
            )
            migrated_finding = conn.execute(
                """SELECT finding_id,fact_id,concept FROM clinical_qc_findings
                   WHERE rule_id='legacy_hcc_reference'"""
            ).fetchone()
            self.assertEqual(migrated_finding[1], expected_fact_id)
            self.assertEqual(migrated_finding[2], "grade")
            self.assertEqual(
                migrated_finding[0],
                CLINICAL.stable_id(
                    "legacy_hcc_reference", "HCC-TACE-Seg", "HCC-1",
                    source_row_id, expected_fact_id, "Well differentiated",
                ),
            )
            CLINICAL.harmonize_low_risk_dataset_facts(conn)
            second = conn.execute(
                """SELECT fact_id, source_row_id, concept, value_normalized,
                          provenance_json
                   FROM clinical_facts"""
            ).fetchone()
            self.assertEqual(tuple(second), tuple(first))
            second_finding = conn.execute(
                """SELECT finding_id,fact_id,concept FROM clinical_qc_findings
                   WHERE rule_id='legacy_hcc_reference'"""
            ).fetchone()
            self.assertEqual(tuple(second_finding), tuple(migrated_finding))
            CLINICAL.apply_wordpress_dataset_inferences(conn, snapshot)
            CLINICAL.materialize_clinical_qc(conn)
            CLINICAL.materialize_subjects(conn)
            subject = conn.execute(
                """SELECT primary_diagnosis, primary_site, grade
                   FROM agent_clinical_subjects
                   WHERE short_title='HCC-TACE-Seg' AND subject_id='HCC-1'"""
            ).fetchone()
            self.assertEqual(
                tuple(subject),
                ("Hepatocellular carcinoma", "Liver", "Well differentiated"),
            )
            grade = conn.execute(
                """SELECT value_text, value_resolved FROM clinical_facts
                   WHERE short_title='HCC-TACE-Seg' AND concept='grade'"""
            ).fetchone()
            self.assertEqual(tuple(grade), ("Well differentiated", "Well differentiated"))
            conn.close()

    def test_hcc_rekey_collision_fails_without_moving_legacy_qc_reference(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(Path(directory) / "clinical.sqlite", replace=True)
            CLINICAL.insert_source(
                conn, source_id="official:hcc", source_kind="tcia_clinical_download",
                short_title="HCC-TACE-Seg", source_signature_value="test",
            )
            CLINICAL.insert_row_and_facts(
                conn,
                source_id="official:hcc", source_kind="tcia_clinical_download",
                short_title="HCC-TACE-Seg", subject_id="HCC-1",
                table_name="clinical.csv", row_number=1,
                row={"PatientID": "HCC-1", "Pathology": "Well differentiated"},
                facts=[("primary_diagnosis", "Well differentiated", "Pathology", None)],
            )
            legacy = conn.execute(
                "SELECT fact_id,source_row_id FROM clinical_facts"
            ).fetchone()
            canonical = CLINICAL.stable_id(
                legacy[1], "grade", "well differentiated", "Pathology"
            )
            conn.execute(
                """INSERT INTO clinical_facts
                   SELECT ?,source_row_id,source_id,source_kind,source_priority,
                          short_title,subject_id,subject_key,'grade',value_text,
                          value_resolved,value_normalized,value_number,unit,
                          original_column,evidence_scope,is_inferred,qc_excluded,
                          qc_status,provenance_json
                   FROM clinical_facts WHERE fact_id=?""",
                (canonical, legacy[0]),
            )
            CLINICAL.insert_qc_finding(
                conn, rule_id="legacy", severity="info", disposition="auto_normalize",
                short_title="HCC-TACE-Seg", fact_id=legacy[0],
                source_row_id=legacy[1], original_value="Well differentiated",
                message="legacy reference",
            )
            with self.assertRaisesRegex(RuntimeError, "collides with an existing fact"):
                CLINICAL.harmonize_low_risk_dataset_facts(conn)
            self.assertIsNotNone(
                conn.execute("SELECT 1 FROM clinical_facts WHERE fact_id=?", (legacy[0],)).fetchone()
            )
            self.assertEqual(
                conn.execute(
                    "SELECT fact_id FROM clinical_qc_findings WHERE rule_id='legacy'"
                ).fetchone()[0],
                legacy[0],
            )
            conn.close()

    def test_hcc_dependent_qc_identity_collision_rolls_back_fact_rekey(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(Path(directory) / "clinical.sqlite", replace=True)
            CLINICAL.insert_source(
                conn, source_id="official:hcc", source_kind="tcia_clinical_download",
                short_title="HCC-TACE-Seg", source_signature_value="test",
            )
            CLINICAL.insert_row_and_facts(
                conn,
                source_id="official:hcc", source_kind="tcia_clinical_download",
                short_title="HCC-TACE-Seg", subject_id="HCC-1",
                table_name="clinical.csv", row_number=1,
                row={"PatientID": "HCC-1", "Pathology": "Well differentiated"},
                facts=[("primary_diagnosis", "Well differentiated", "Pathology", None)],
            )
            legacy = conn.execute(
                "SELECT fact_id,source_row_id FROM clinical_facts"
            ).fetchone()
            canonical = CLINICAL.stable_id(
                legacy[1], "grade", "well differentiated", "Pathology"
            )
            CLINICAL.insert_qc_finding(
                conn, rule_id="legacy", severity="info", disposition="auto_normalize",
                short_title="HCC-TACE-Seg", subject_id="HCC-1", fact_id=legacy[0],
                source_row_id=legacy[1], original_value="Well differentiated",
                message="legacy reference",
            )
            replacement_id = CLINICAL.stable_id(
                "legacy", "HCC-TACE-Seg", "HCC-1", legacy[1], canonical,
                "Well differentiated",
            )
            conn.execute(
                """INSERT INTO clinical_qc_findings
                   SELECT ?, 'collision', severity, disposition, review_status,
                          short_title, subject_id, subject_key, source_id, source_row_id,
                          NULL, concept, original_value, resolved_value, unit,
                          'preexisting collision', provenance_json
                   FROM clinical_qc_findings WHERE rule_id='legacy'""",
                (replacement_id,),
            )
            with self.assertRaises(sqlite3.IntegrityError):
                CLINICAL.harmonize_low_risk_dataset_facts(conn)
            self.assertIsNotNone(
                conn.execute("SELECT 1 FROM clinical_facts WHERE fact_id=?", (legacy[0],)).fetchone()
            )
            self.assertIsNone(
                conn.execute("SELECT 1 FROM clinical_facts WHERE fact_id=?", (canonical,)).fetchone()
            )
            self.assertEqual(
                conn.execute(
                    "SELECT fact_id FROM clinical_qc_findings WHERE rule_id='legacy'"
                ).fetchone()[0],
                legacy[0],
            )
            conn.close()

    def test_validation_rejects_qc_fact_reference_orphans(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "clinical.sqlite"
            conn = CLINICAL.init_db(db, replace=True)
            CLINICAL.insert_qc_finding(
                conn, rule_id="orphan", severity="high", disposition="manual_review",
                short_title="TEST", fact_id="missing-fact", message="orphan",
            )
            conn.commit()
            conn.close()
            with self.assertRaisesRegex(RuntimeError, '"qc_fact_orphan_count": 1'):
                CLINICAL.validate(db)

    def test_wordpress_spelling_only_changes_exact_normalized_matches(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(Path(directory) / "clinical.sqlite", replace=True)
            CLINICAL.insert_source(
                conn,
                source_id="test:spelling",
                source_kind="idc_clinical",
                short_title="TEST",
                source_signature_value="spelling-test",
            )
            CLINICAL.insert_row_and_facts(
                conn,
                source_id="test:spelling",
                source_kind="idc_clinical",
                short_title="TEST",
                subject_id="SUB-1",
                table_name="clinical",
                row_number=1,
                row={"subject_id": "SUB-1"},
                facts=[
                    ("primary_diagnosis", "squamous cell carcinoma", "diagnosis", None),
                    ("primary_diagnosis", "Lung Adenocarcinoma", "subtype", None),
                    ("primary_site", "kidney", "site", None),
                ],
                has_imaging=True,
            )
            for concept, label in (
                ("primary_diagnosis", "Squamous Cell Carcinoma"),
                ("primary_site", "Kidney"),
            ):
                conn.execute(
                    """INSERT INTO clinical_dataset_inferences
                       (short_title, concept, source_field, raw_value,
                        inferred_value, eligible, eligibility_reason)
                       VALUES ('TEST', ?, 'wordpress', ?, ?, 1, 'eligible')""",
                    (concept, label, label),
                )

            result = CLINICAL.harmonize_wordpress_display_spellings(conn)
            self.assertEqual(result["facts_mapped"], 2)
            facts = {
                row[0]: (row[1], row[2])
                for row in conn.execute(
                    """SELECT value_text, value_resolved, value_normalized
                       FROM clinical_facts"""
                )
            }
            self.assertEqual(
                facts["squamous cell carcinoma"],
                ("Squamous Cell Carcinoma", "squamous cell carcinoma"),
            )
            self.assertEqual(facts["kidney"], ("Kidney", "kidney"))
            self.assertEqual(
                facts["Lung Adenocarcinoma"],
                ("Lung Adenocarcinoma", "lung adenocarcinoma"),
            )
            conn.close()

    def test_analysis_result_inherits_collection_facts_by_exact_patient_id(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot = root / "snapshot.sqlite"
            snapshot_conn = sqlite3.connect(snapshot)
            snapshot_conn.executescript(
                """
                CREATE TABLE agent_datasets (
                    source TEXT, short_title TEXT, title TEXT, link TEXT,
                    hidden INTEGER, source_collections TEXT
                );
                INSERT INTO agent_datasets VALUES
                    ('collections', 'TCGA-GBM', 'TCGA Glioblastoma',
                     'https://example.test/tcga-gbm', 0, ''),
                    ('analysis-results', 'GBM-RESULT', 'Derived GBM result',
                     'https://example.test/gbm-result', 0,
                     'Original images and patients from TCGA-GBM');
                CREATE TABLE agent_current_downloads (
                    short_title TEXT, parent_source TEXT, hidden INTEGER
                );
                """
            )
            snapshot_conn.close()

            conn = CLINICAL.init_db(root / "clinical.sqlite", replace=True)
            for source_id, source_kind, short_title in (
                ("official:gbm", "tcia_clinical_download", "TCGA-GBM"),
                ("dicom:result", "dicom", "GBM-RESULT"),
            ):
                CLINICAL.insert_source(
                    conn,
                    source_id=source_id,
                    source_kind=source_kind,
                    short_title=short_title,
                    source_signature_value=source_id,
                )
            CLINICAL.insert_row_and_facts(
                conn,
                source_id="official:gbm",
                source_kind="tcia_clinical_download",
                short_title="TCGA-GBM",
                subject_id="TCGA-01-0001",
                table_name="clinical.csv",
                row_number=1,
                row={"PatientID": "TCGA-01-0001"},
                facts=[
                    ("sex_at_birth", "Female", "sex", None),
                    ("primary_diagnosis", "Glioblastoma", "diagnosis", None),
                    ("primary_site", "Brain", "site", None),
                    (
                        "age_at_imaging_years",
                        "55",
                        "PatientAge",
                        "years",
                    ),
                ],
                has_imaging=True,
            )
            for row_number, subject_id in enumerate(
                ("TCGA-01-0001", "TCGA-01-9999"), start=1
            ):
                CLINICAL.insert_row_and_facts(
                    conn,
                    source_id="dicom:result",
                    source_kind="dicom",
                    short_title="GBM-RESULT",
                    subject_id=subject_id,
                    table_name="legacy.idc_index",
                    row_number=row_number,
                    row={"PatientID": subject_id, "PatientSex": "M"},
                    facts=[("sex_at_birth", "M", "PatientSex", None)],
                    has_imaging=True,
                )
                conn.execute(
                    """INSERT INTO clinical_imaging_subjects
                       (subject_key, short_title, subject_id, imaging_source)
                       VALUES (?, 'GBM-RESULT', ?, 'dicom')""",
                    (f"gbmresult:{subject_id.lower()}", subject_id),
                )

            CLINICAL.materialize_clinical_qc(conn)
            CLINICAL.materialize_subjects(conn)
            result = CLINICAL.inherit_analysis_result_clinical_facts(
                conn, snapshot
            )
            CLINICAL.materialize_clinical_qc(conn)
            CLINICAL.materialize_subjects(conn)

            self.assertEqual(result["relationships"], 1)
            self.assertEqual(result["matched_subjects"], 1)
            self.assertEqual(result["inherited_facts"], 3)
            relationship = conn.execute(
                """SELECT target_short_title, source_short_title,
                          target_subjects, matched_subjects, inherited_facts,
                          status
                   FROM agent_clinical_dataset_relationships"""
            ).fetchone()
            self.assertEqual(
                tuple(relationship),
                ("GBM-RESULT", "TCGA-GBM", 2, 1, 3, "matched"),
            )
            matched = conn.execute(
                """SELECT sex_at_birth, primary_diagnosis, primary_site,
                          age_at_imaging_years
                   FROM agent_clinical_subjects
                   WHERE short_title = 'GBM-RESULT'
                     AND subject_id = 'TCGA-01-0001'"""
            ).fetchone()
            self.assertEqual(
                tuple(matched), ("Male", "Glioblastoma", "Brain", None)
            )
            unmatched = conn.execute(
                """SELECT primary_diagnosis, primary_site
                   FROM agent_clinical_subjects
                   WHERE short_title = 'GBM-RESULT'
                     AND subject_id = 'TCGA-01-9999'"""
            ).fetchone()
            self.assertEqual(tuple(unmatched), (None, None))
            inherited = conn.execute(
                """SELECT evidence_scope, source_priority, provenance_json
                   FROM clinical_facts
                   WHERE short_title = 'GBM-RESULT'
                     AND concept = 'primary_diagnosis'
                     AND source_kind =
                         'tcia_collection_subject_inheritance'"""
            ).fetchone()
            self.assertEqual(tuple(inherited)[:2], ("patient_inherited", 75))
            provenance = json.loads(inherited["provenance_json"])
            self.assertEqual(
                provenance["inherited_from_short_title"], "TCGA-GBM"
            )
            self.assertEqual(
                provenance["inherited_from_subject_id"], "TCGA-01-0001"
            )
            conn.close()

    def test_analysis_result_inherits_from_reviewed_participant_inventory(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot = root / "snapshot.sqlite"
            snapshot_conn = sqlite3.connect(snapshot)
            snapshot_conn.executescript(
                """
                CREATE TABLE agent_datasets (
                    source TEXT, short_title TEXT, title TEXT, link TEXT,
                    hidden INTEGER, source_collections TEXT
                );
                INSERT INTO agent_datasets VALUES
                    ('collections', 'NLST', 'National Lung Screening Trial',
                     'https://example.test/nlst', 0, ''),
                    ('analysis-results', 'LIDC-annot-NLST501',
                     'NLST annotations', 'https://example.test/lidc-nlst', 0,
                     'Patients and images from NLST');
                CREATE TABLE agent_current_downloads (
                    short_title TEXT, parent_source TEXT, hidden INTEGER
                );
                """
            )
            snapshot_conn.close()
            reviewed = root / "reviewed.csv"
            reviewed.write_text(
                "dataset_type,short_title,download_id,participant_id,"
                "raw_participant_id,participant_role,source_file,source_locator\n"
                "Analysis Result,LIDC-annot-NLST501,55734,100206,100206,"
                "described_subject,LIDC-patients.csv,row:2\n",
                encoding="utf-8",
            )

            conn = CLINICAL.init_db(root / "clinical.sqlite", replace=True)
            CLINICAL.insert_source(
                conn,
                source_id="idc-clinical:nlst:nlst_prsn",
                source_kind="idc_clinical",
                short_title="NLST",
                source_signature_value="nlst-test",
            )
            CLINICAL.insert_row_and_facts(
                conn,
                source_id="idc-clinical:nlst:nlst_prsn",
                source_kind="idc_clinical",
                short_title="NLST",
                subject_id="100206",
                table_name="nlst_prsn",
                row_number=2,
                row={"dicom_patient_id": "100206", "can_scr": "0"},
                facts=[("sex_at_birth", "Female", "gender", None)],
                has_imaging=True,
            )
            CLINICAL.harmonize_nlst_clinical_facts(conn)
            CLINICAL.materialize_clinical_qc(conn)
            CLINICAL.materialize_subjects(conn)

            result = CLINICAL.inherit_analysis_result_clinical_facts(
                conn, snapshot, reviewed_participants_csv=reviewed
            )
            CLINICAL.materialize_clinical_qc(conn)
            CLINICAL.materialize_subjects(conn)
            self.assertEqual(result["relationships_using_reviewed_participants"], 1)
            self.assertEqual(result["target_subjects"], 1)
            self.assertEqual(result["matched_subjects"], 1)
            inherited = conn.execute(
                """SELECT primary_diagnosis, primary_site, sex_at_birth,
                          screening_result
                   FROM agent_clinical_subjects
                   WHERE short_title='LIDC-annot-NLST501'
                     AND subject_id='100206'"""
            ).fetchone()
            self.assertEqual(
                tuple(inherited), ("Non-Cancer", None, "Female", "No Cancer")
            )
            relationship = conn.execute(
                """SELECT target_subjects, matched_subjects, status,
                          provenance_json
                   FROM agent_clinical_dataset_relationships"""
            ).fetchone()
            self.assertEqual(tuple(relationship)[:3], (1, 1, "matched"))
            provenance = json.loads(relationship["provenance_json"])
            self.assertEqual(
                provenance["target_participant_inventory"]["participants"], 1
            )
            self.assertEqual(
                provenance["target_participant_inventory"]["sha256"],
                CLINICAL.file_sha256(reviewed),
            )
            conn.close()

    def test_reviewed_dataset_zero_ages_are_excluded_as_missing(self) -> None:
        datasets = (
            "CMB-AML",
            "CMB-CRC",
            "CMB-GEC",
            "CMB-LCA",
            "CMB-MEL",
            "CMB-MML",
            "CMB-PCA",
            "GLIS-RT",
            "Head-Neck Cetuximab",
        )
        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(
                Path(directory) / "reviewed-zero.sqlite", replace=True
            )
            for row_number, short_title in enumerate(datasets, start=1):
                source_id = f"dicom:{CLINICAL.normalize_name(short_title)}"
                CLINICAL.insert_source(
                    conn,
                    source_id=source_id,
                    source_kind="dicom",
                    short_title=short_title,
                    source_signature_value=source_id,
                )
                CLINICAL.insert_row_and_facts(
                    conn,
                    source_id=source_id,
                    source_kind="dicom",
                    short_title=short_title,
                    subject_id=f"SUB-{row_number}",
                    table_name="legacy.idc_index",
                    row_number=1,
                    row={"PatientAge": "0"},
                    facts=[
                        ("age_at_imaging_years", "0", "PatientAge", "years")
                    ],
                    has_imaging=True,
                )

            counts = CLINICAL.materialize_clinical_qc(conn)
            self.assertEqual(counts, {"auto_exclude": len(datasets)})
            self.assertEqual(
                conn.execute(
                    """SELECT COUNT(*) FROM clinical_facts
                       WHERE qc_status = 'excluded_dataset_zero_age_missing'"""
                ).fetchone()[0],
                len(datasets),
            )
            self.assertEqual(
                conn.execute(
                    """SELECT COUNT(*) FROM clinical_qc_findings
                       WHERE rule_id = 'dicom_age_zero_review'"""
                ).fetchone()[0],
                0,
            )
            conn.close()

    def test_acrin_fmiso_official_age_resolves_zero_age_review(self) -> None:
        self.assertEqual(
            CLINICAL.choose_subject_column(["cn", "entryage"], "ACRIN-FMISO-Brain"),
            "cn",
        )
        self.assertEqual(
            CLINICAL.normalize_official_subject_id("ACRIN-FMISO-Brain", "36.0"),
            "ACRIN-FMISO-Brain-036",
        )
        self.assertEqual(
            CLINICAL.concept_for_source_column(
                "ACRIN-FMISO-Brain", "entryage"
            ),
            "age_at_enrollment_years",
        )
        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(
                Path(directory) / "acrin-fmiso.sqlite", replace=True
            )
            for source_id, source_kind in (
                ("official:fmiso", "tcia_clinical_download"),
                ("dicom:fmiso", "dicom"),
            ):
                CLINICAL.insert_source(
                    conn,
                    source_id=source_id,
                    source_kind=source_kind,
                    short_title="ACRIN-FMISO-Brain",
                    source_signature_value=source_id,
                )
            CLINICAL.insert_row_and_facts(
                conn,
                source_id="official:fmiso",
                source_kind="tcia_clinical_download",
                short_title="ACRIN-FMISO-Brain",
                subject_id="ACRIN-FMISO-Brain-036",
                table_name="A0.csv",
                row_number=1,
                row={"cn": "36", "entryage": "64"},
                facts=[
                    ("age_at_enrollment_years", "64", "entryage", "years")
                ],
                has_imaging=True,
            )
            CLINICAL.insert_row_and_facts(
                conn,
                source_id="dicom:fmiso",
                source_kind="dicom",
                short_title="ACRIN-FMISO-Brain",
                subject_id="ACRIN-FMISO-Brain-036",
                table_name="legacy.idc_index",
                row_number=1,
                row={"PatientAge": "0"},
                facts=[
                    ("age_at_imaging_years", "0", "PatientAge", "years")
                ],
                has_imaging=True,
            )
            counts = CLINICAL.materialize_clinical_qc(conn)
            CLINICAL.materialize_subjects(conn)
            self.assertEqual(counts, {"auto_exclude": 1})
            subject = conn.execute(
                """SELECT age_at_enrollment_years, age_at_imaging_years
                   FROM clinical_subjects"""
            ).fetchone()
            self.assertEqual(tuple(subject), ("64", None))
            self.assertEqual(
                conn.execute(
                    """SELECT rule_id FROM clinical_qc_findings"""
                ).fetchone()[0],
                "acrin_fmiso_dicom_zero_age_missing",
            )
            conn.close()

    def test_acrin_fmiso_a0_csv_ingests_cn_and_entryage(self) -> None:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("A0.csv", "cn,entryage\n36,64\n44,48\n")
        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(
                Path(directory) / "acrin-fmiso-ingest.sqlite", replace=True
            )
            for subject_id in (
                "ACRIN-FMISO-Brain-036",
                "ACRIN-FMISO-Brain-044",
            ):
                conn.execute(
                    """INSERT INTO clinical_imaging_subjects
                       (subject_key, short_title, subject_id, imaging_source)
                       VALUES (?, ?, ?, 'dicom')""",
                    (
                        f"acrinfmisobrain:{subject_id.lower()}",
                        "ACRIN-FMISO-Brain",
                        subject_id,
                    ),
                )
            row = {
                "short_title": "ACRIN-FMISO-Brain",
                "download_url": "https://example.test/clinical.zip",
                "download_title": "ACRIN FMISO clinical data",
                "date_updated": "2026-01-01",
                "download_id": "6684",
                "file_types": "CSV",
            }
            loaded_rows, subjects = CLINICAL.ingest_official_bytes(
                conn,
                row,
                source_id="official:fmiso",
                signature="test",
                data=buffer.getvalue(),
            )
            self.assertEqual((loaded_rows, subjects), (2, 2))
            self.assertEqual(
                [tuple(item) for item in conn.execute(
                    """SELECT subject_id, concept, value_text
                       FROM clinical_facts ORDER BY subject_id"""
                )],
                [
                    (
                        "ACRIN-FMISO-Brain-036",
                        "age_at_enrollment_years",
                        "64",
                    ),
                    (
                        "ACRIN-FMISO-Brain-044",
                        "age_at_enrollment_years",
                        "48",
                    ),
                ],
            )
            conn.close()

    def test_qc_decodes_audited_codes_and_classifies_ingestion_warnings(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(
                Path(directory) / "codes-warnings.sqlite", replace=True
            )
            CLINICAL.insert_source(
                conn,
                source_id="official:colorectal",
                source_kind="tcia_clinical_download",
                short_title="Colorectal-Liver-Metastases",
                source_signature_value="official",
            )
            CLINICAL.insert_row_and_facts(
                conn,
                source_id="official:colorectal",
                source_kind="tcia_clinical_download",
                short_title="Colorectal-Liver-Metastases",
                subject_id="CRLM-1",
                table_name="Clinical.xlsx",
                row_number=1,
                row={"Sex": "2", "Vital status": "1", "Age": "57"},
                facts=[
                    ("sex_at_birth", "2", "Sex", None),
                    ("vital_status", "1", "Vital status", None),
                    ("age_at_treatment_years", "57", "Age", "years"),
                ],
                has_imaging=True,
            )
            CLINICAL.warning(
                conn,
                "subject_column_not_found",
                "No subject identifier in Clinical.xlsx::Data Dictionary; "
                "columns=['Data Category', 'Description']",
                source_id="official:colorectal",
                short_title="Colorectal-Liver-Metastases",
            )
            CLINICAL.warning(
                conn,
                "subject_column_not_found",
                "No subject identifier in A0.csv; columns=['cn', 'entryage']",
                source_id="official:colorectal",
                short_title="Colorectal-Liver-Metastases",
            )

            counts = CLINICAL.materialize_clinical_qc(conn)
            CLINICAL.materialize_subjects(conn)
            self.assertEqual(
                counts,
                {"accepted_skip": 1, "auto_normalize": 2, "manual_review": 1},
            )
            subject = conn.execute(
                """SELECT sex_at_birth, vital_status, age_at_treatment_years,
                          age_at_imaging_years FROM clinical_subjects"""
            ).fetchone()
            self.assertEqual(tuple(subject), ("Female", "Dead", "57", None))
            dispositions = dict(
                conn.execute(
                    """SELECT rule_id, disposition FROM clinical_qc_findings
                       WHERE rule_id LIKE '%table'
                          OR rule_id = 'subject_identifier_mapping_required'"""
                )
            )
            self.assertEqual(
                dispositions,
                {
                    "expected_non_patient_reference_table": "accepted_skip",
                    "subject_identifier_mapping_required": "manual_review",
                },
            )
            conn.close()

    def test_hnc_imrt_zero_age_is_preserved_but_excluded_as_missing(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "hnc-imrt.sqlite"
            conn = CLINICAL.init_db(db_path, replace=True)
            CLINICAL.insert_source(
                conn,
                source_id="dicom:hncimrt7033",
                source_kind="dicom",
                short_title="HNC-IMRT-70-33",
                source_signature_value="dicom",
            )
            for row_number, (subject_id, age) in enumerate(
                (("HNC_001", "0"), ("HNC_002", "55")),
                start=1,
            ):
                CLINICAL.insert_row_and_facts(
                    conn,
                    source_id="dicom:hncimrt7033",
                    source_kind="dicom",
                    short_title="HNC-IMRT-70-33",
                    subject_id=subject_id,
                    table_name="legacy.idc_index",
                    row_number=row_number,
                    row={"PatientID": subject_id, "PatientAge": age},
                    facts=[
                        ("age_at_imaging_years", age, "PatientAge", "years")
                    ],
                    has_imaging=True,
                )

            counts = CLINICAL.materialize_clinical_qc(conn)
            CLINICAL.materialize_subjects(conn)
            conn.commit()

            self.assertEqual(counts, {"auto_exclude": 1})
            zero = conn.execute(
                """SELECT value_text, qc_excluded, qc_status
                   FROM clinical_facts WHERE subject_id = 'HNC_001'"""
            ).fetchone()
            self.assertEqual(
                tuple(zero),
                ("0", 1, "excluded_hnc_imrt_zero_age_missing"),
            )
            self.assertIsNone(
                conn.execute(
                    """SELECT age_at_imaging_years FROM clinical_subjects
                       WHERE subject_id = 'HNC_001'"""
                ).fetchone()
            )
            self.assertEqual(
                conn.execute(
                    """SELECT age_at_imaging_years FROM clinical_subjects
                       WHERE subject_id = 'HNC_002'"""
                ).fetchone()[0],
                "55",
            )
            finding = conn.execute(
                """SELECT rule_id, disposition FROM clinical_qc_findings"""
            ).fetchone()
            self.assertEqual(
                tuple(finding),
                ("hnc_imrt_dicom_zero_age_missing", "auto_exclude"),
            )
            conn.close()

    def test_radcure_qc_prefers_official_age_and_flags_sex_conflict(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory) / "radcure.sqlite"
            conn = CLINICAL.init_db(db_path, replace=True)
            CLINICAL.insert_source(
                conn,
                source_id="official:radcure",
                source_kind="tcia_clinical_download",
                short_title="RADCURE",
                source_signature_value="official",
            )
            CLINICAL.insert_source(
                conn,
                source_id="dicom:radcure",
                source_kind="dicom",
                short_title="RADCURE",
                source_signature_value="dicom",
            )
            for row_number, (subject_id, official_age, dicom_age) in enumerate(
                (("RADCURE-1", "72.3", "0"), ("RADCURE-2", "60.1", "60")),
                start=1,
            ):
                CLINICAL.insert_row_and_facts(
                    conn,
                    source_id="official:radcure",
                    source_kind="tcia_clinical_download",
                    short_title="RADCURE",
                    subject_id=subject_id,
                    table_name="RADCURE_Clinical.xlsx",
                    row_number=row_number,
                    row={
                        "PatientID": subject_id,
                        "Age": official_age,
                        "Sex": "Female",
                    },
                    facts=[
                        ("age_at_imaging_years", official_age, "Age", None),
                        ("sex_at_birth", "Female", "Sex", None),
                    ],
                    has_imaging=True,
                )
                CLINICAL.insert_row_and_facts(
                    conn,
                    source_id="dicom:radcure",
                    source_kind="dicom",
                    short_title="RADCURE",
                    subject_id=subject_id,
                    table_name="legacy.idc_index",
                    row_number=row_number,
                    row={
                        "PatientID": subject_id,
                        "PatientAge": dicom_age,
                        "PatientSex": "M" if row_number == 1 else "F",
                    },
                    facts=[
                        (
                            "age_at_imaging_years",
                            dicom_age,
                            "PatientAge",
                            "years",
                        ),
                        (
                            "sex_at_birth",
                            "M" if row_number == 1 else "F",
                            "PatientSex",
                            None,
                        ),
                    ],
                    has_imaging=True,
                )

            counts = CLINICAL.materialize_clinical_qc(conn)
            CLINICAL.materialize_subjects(conn)
            conn.commit()

            self.assertEqual(counts, {"auto_exclude": 2, "manual_review": 1})
            subjects = conn.execute(
                """SELECT subject_id, age_at_imaging_years, sex_at_birth
                   FROM clinical_subjects ORDER BY subject_id"""
            ).fetchall()
            self.assertEqual(
                [tuple(row) for row in subjects],
                [
                    ("RADCURE-1", "72.3", "Female"),
                    ("RADCURE-2", "60.1", "Female"),
                ],
            )
            excluded = conn.execute(
                """SELECT COUNT(*) FROM clinical_facts
                   WHERE source_kind = 'dicom'
                     AND concept = 'age_at_imaging_years'
                     AND qc_excluded = 1
                     AND qc_status = 'superseded_by_official_radcure_age'"""
            ).fetchone()[0]
            self.assertEqual(excluded, 2)
            findings = conn.execute(
                """SELECT rule_id, disposition, original_value, resolved_value
                   FROM clinical_qc_findings ORDER BY rule_id, original_value"""
            ).fetchall()
            self.assertEqual(
                [tuple(row) for row in findings],
                [
                    (
                        "radcure_dicom_age_superseded",
                        "auto_exclude",
                        "0",
                        "72.3",
                    ),
                    (
                        "radcure_dicom_age_superseded",
                        "auto_exclude",
                        "60",
                        "60.1",
                    ),
                    (
                        "radcure_sex_source_conflict",
                        "manual_review",
                        "M",
                        "Female",
                    ),
                ],
            )
            self.assertEqual(
                conn.execute(
                    """SELECT COUNT(*) FROM agent_clinical_conflicts
                       WHERE concept = 'age_at_imaging_years'"""
                ).fetchone()[0],
                0,
            )
            review_csv = Path(directory) / "radcure-review.csv"
            exported = CLINICAL.export_qc_findings(
                db_path, review_csv, short_title="RADCURE"
            )
            self.assertEqual(exported["rows"], 1)
            self.assertIn(
                "radcure_sex_source_conflict", review_csv.read_text()
            )
            conn.close()

    def test_age_qc_preserves_source_values_and_cleans_resolved_subjects(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db_path = root / "clinical.sqlite"
            conn = CLINICAL.init_db(db_path, replace=True)
            CLINICAL.insert_source(
                conn,
                source_id="official:crowds",
                source_kind="tcia_clinical_download",
                short_title="Crowds-Cure-2017",
                source_signature_value="crowds",
            )
            CLINICAL.insert_row_and_facts(
                conn,
                source_id="official:crowds",
                source_kind="tcia_clinical_download",
                short_title="Crowds-Cure-2017",
                subject_id="TCGA-TEST",
                table_name="ccc2017clinical.csv",
                row_number=1,
                row={"PatientID": "TCGA-TEST", "age_at_diagnosis": "32364"},
                facts=[
                    ("age_at_diagnosis", "32364", "age_at_diagnosis", None)
                ],
            )
            CLINICAL.insert_row_and_facts(
                conn,
                source_id="official:crowds",
                source_kind="tcia_clinical_download",
                short_title="Crowds-Cure-2017",
                subject_id="TCGA-MISSING",
                table_name="ccc2017clinical.csv",
                row_number=2,
                row={"PatientID": "TCGA-MISSING", "age_at_diagnosis": "--"},
                facts=[("age_at_diagnosis", "--", "age_at_diagnosis", None)],
            )
            CLINICAL.insert_source(
                conn,
                source_id="dicom:headneck",
                source_kind="dicom",
                short_title="Head-Neck-PET-CT",
                source_signature_value="dicom",
            )
            for row_number, (subject_id, value) in enumerate(
                (("PLACEHOLDER", "999"), ("ZERO", "0"), ("VALID", "45")),
                start=1,
            ):
                CLINICAL.insert_row_and_facts(
                    conn,
                    source_id="dicom:headneck",
                    source_kind="dicom",
                    short_title="Head-Neck-PET-CT",
                    subject_id=subject_id,
                    table_name="legacy.idc_index",
                    row_number=row_number,
                    row={"PatientID": subject_id, "PatientAge": value},
                    facts=[
                        ("age_at_imaging_years", value, "PatientAge", "years")
                    ],
                    has_imaging=True,
                )
            CLINICAL.insert_row_and_facts(
                conn,
                source_id="dicom:headneck",
                source_kind="dicom",
                short_title="Head-Neck-PET-CT",
                subject_id="Explanations",
                table_name="clinical.xlsx::Excluded",
                row_number=12,
                row={"Patient #": "Explanations", "Sex": "curation note"},
                facts=[("sex_at_birth", "curation note", "Sex", None)],
            )

            counts = CLINICAL.materialize_clinical_qc(conn)
            CLINICAL.materialize_subjects(conn)
            conn.commit()

            crowds = conn.execute(
                """SELECT value_text, value_resolved, value_number, unit,
                          qc_excluded, qc_status
                   FROM clinical_facts
                   WHERE subject_id = 'TCGA-TEST'"""
            ).fetchone()
            self.assertEqual(crowds["value_text"], "32364")
            self.assertEqual(crowds["value_resolved"], "88.61")
            self.assertAlmostEqual(crowds["value_number"], 32364 / 365.25)
            self.assertEqual(crowds["unit"], "years")
            self.assertEqual(crowds["qc_excluded"], 0)
            self.assertEqual(
                crowds["qc_status"], "normalized_age_days_to_years"
            )
            self.assertEqual(
                conn.execute(
                    """SELECT age_at_diagnosis FROM clinical_subjects
                       WHERE subject_id = 'TCGA-TEST'"""
                ).fetchone()[0],
                "88.61",
            )
            self.assertEqual(
                conn.execute(
                    """SELECT age_at_imaging_years FROM clinical_subjects
                       WHERE subject_id = 'VALID'"""
                ).fetchone()[0],
                "45",
            )
            excluded_subjects = {
                row[0]
                for row in conn.execute(
                    """SELECT subject_id FROM clinical_subjects
                       WHERE subject_id IN
                           ('TCGA-MISSING', 'PLACEHOLDER', 'ZERO',
                            'Explanations')"""
                )
            }
            self.assertEqual(excluded_subjects, set())
            self.assertEqual(counts["manual_review"], 1)
            self.assertEqual(
                conn.execute(
                    """SELECT COUNT(*) FROM clinical_qc_findings
                       WHERE disposition = 'auto_normalize'"""
                ).fetchone()[0],
                1,
            )

            csv_path = root / "manual-review.csv"
            exported = CLINICAL.export_qc_findings(db_path, csv_path)
            self.assertEqual(exported["rows"], 1)
            self.assertIn("dicom_age_zero_review", csv_path.read_text())
            conn.close()

    def test_sex_codes_follow_dataset_specific_dictionaries(self) -> None:
        self.assertEqual(
            CLINICAL.decode_dataset_concept(
                "HCC-TACE-Seg", "sex_at_birth", "1.0"
            ),
            "Male",
        )
        self.assertEqual(
            CLINICAL.decode_dataset_concept(
                "EA1141", "sex_at_birth", "1"
            ),
            "Female",
        )
        self.assertEqual(
            CLINICAL.decode_dataset_concept(
                "UNMAPPED", "sex_at_birth", "1"
            ),
            "1",
        )

    def test_idc_dictionary_matches_integral_float_codes_and_label_fallback(
        self,
    ) -> None:
        mapping = CLINICAL.idc_value_mapping(
            [
                {"option_code": "1.0", "option_description": "Male"},
                {"option_code": "2.0", "option_description": "Female"},
            ]
        )
        self.assertEqual(mapping["1"], "Male")
        self.assertEqual(mapping["2"], "Female")
        label_mapping = CLINICAL.idc_value_mapping(
            [
                {"option_code": "1", "option_description": None},
                {"option_code": "2", "option_description": None},
            ],
            "Sex: 1=Male, 2=Female",
        )
        self.assertEqual(label_mapping, {"1": "Male", "2": "Female"})

    @staticmethod
    def _victre_archive(
        density: str, members: dict[str, str]
    ) -> bytes:
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            for seed, content in members.items():
                payload = content.encode("utf-8")
                info = tarfile.TarInfo(
                    f"{density}/SP/pcl_{seed}_crop.loc"
                )
                info.size = len(payload)
                archive.addfile(info, io.BytesIO(payload))
        return buffer.getvalue()

    def test_schema_v4_source_rows_are_reused_with_patient_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            previous = root / "v4.sqlite"
            old = sqlite3.connect(previous)
            old.executescript(
                """
                CREATE TABLE clinical_sources (
                    source_id TEXT PRIMARY KEY, source_kind TEXT,
                    source_priority INTEGER, source_lineage TEXT,
                    short_title TEXT, source_url TEXT, source_date TEXT,
                    source_signature TEXT, artifact_sha256 TEXT,
                    artifact_bytes INTEGER, provenance_json TEXT
                );
                CREATE TABLE clinical_rows (
                    source_row_id TEXT PRIMARY KEY, source_id TEXT,
                    short_title TEXT, subject_id TEXT, subject_key TEXT,
                    table_name TEXT, row_number INTEGER, has_imaging INTEGER,
                    row_json TEXT, row_sha256 TEXT
                );
                CREATE TABLE clinical_facts (
                    fact_id TEXT PRIMARY KEY, source_row_id TEXT, source_id TEXT,
                    source_kind TEXT, source_priority INTEGER, short_title TEXT,
                    subject_id TEXT, subject_key TEXT, concept TEXT,
                    value_text TEXT, value_normalized TEXT, value_number REAL,
                    unit TEXT, original_column TEXT, provenance_json TEXT
                );
                CREATE TABLE clinical_build_warnings (
                    warning_id INTEGER PRIMARY KEY, source_id TEXT,
                    short_title TEXT, warning_type TEXT, warning_text TEXT
                );
                INSERT INTO clinical_sources VALUES
                    ('cda:test', 'cda', 200, 'cda:test', 'TEST', '', '',
                     'sig', '', NULL, '{}');
                INSERT INTO clinical_rows VALUES
                    ('row', 'cda:test', 'TEST', 'SUB-1', 'test:sub-1',
                     'subject', 1, 1, '{}', 'hash');
                INSERT INTO clinical_facts VALUES
                    ('fact', 'row', 'cda:test', 'cda', 200, 'TEST', 'SUB-1',
                     'test:sub-1', 'primary_site', 'Lung', 'lung', NULL,
                     NULL, 'primary_site', '{}');
                """
            )
            old.commit()
            old.close()

            conn = CLINICAL.init_db(root / "v5.sqlite", replace=True)
            self.assertTrue(
                CLINICAL.copy_source_from_previous(conn, previous, "cda:test")
            )
            fact = conn.execute(
                """SELECT evidence_scope, is_inferred
                   FROM clinical_facts WHERE fact_id = 'fact'"""
            ).fetchone()
            self.assertEqual(tuple(fact), ("patient", 0))
            conn.close()

    def test_linked_source_reuses_verified_previous_rows_when_refresh_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            previous_path = root / "previous.sqlite"
            previous = CLINICAL.init_db(previous_path, replace=True)
            source_id = "tcia-linked-external:ivygap:allen-tumor-details"
            CLINICAL.insert_source(
                previous,
                source_id=source_id,
                source_kind="tcia_linked_external_clinical",
                short_title="IvyGAP",
                source_signature_value="verified-signature",
                source_lineage="tcia-linked-external:ivygap:allen-institute",
            )
            CLINICAL.insert_row_and_facts(
                previous,
                source_id=source_id,
                source_kind="tcia_linked_external_clinical",
                short_title="IvyGAP",
                subject_id="W1",
                table_name="allen.tumor_details",
                row_number=1,
                row={"tumor_name": "W1-1-1"},
                facts=[("primary_diagnosis", "Glioblastoma", "tumor_name", None)],
            )
            previous.execute(
                """INSERT INTO clinical_downloads
                   (source_id, short_title, source_signature, ingest_status,
                    rows_loaded, subjects_loaded)
                   VALUES (?, 'IvyGAP', 'verified-signature', 'loaded', 1, 1)""",
                (source_id,),
            )
            previous.commit()
            previous.close()

            current = CLINICAL.init_db(root / "current.sqlite", replace=True)
            self.assertTrue(
                CLINICAL.reuse_linked_source_from_previous(
                    current,
                    previous_path,
                    source_id,
                    short_title="IvyGAP",
                    live_status="failed",
                )
            )
            self.assertEqual(
                current.execute(
                    "SELECT COUNT(*) FROM clinical_facts WHERE source_id = ?",
                    (source_id,),
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                current.execute(
                    "SELECT ingest_status FROM clinical_downloads WHERE source_id = ?",
                    (source_id,),
                ).fetchone()[0],
                "reused",
            )
            self.assertEqual(
                current.execute(
                    "SELECT warning_type FROM clinical_build_warnings"
                ).fetchone()[0],
                "linked_source_reused_after_refresh_unavailable",
            )
            current.close()

    def test_wordpress_single_label_fallback_is_explicit_and_non_overwriting(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot = root / "snapshot.sqlite"
            snapshot_conn = sqlite3.connect(snapshot)
            snapshot_conn.executescript(
                """
                CREATE TABLE agent_datasets (
                    short_title TEXT,
                    title TEXT,
                    link TEXT,
                    date_updated TEXT,
                    dataset_type TEXT,
                    hidden INTEGER,
                    cancer_types TEXT,
                    cancer_locations TEXT,
                    summary TEXT,
                    abstract TEXT,
                    detailed_description TEXT
                );
                INSERT INTO agent_datasets VALUES
                    ('TEST', 'Test', 'https://example.test/test', '2026-01-01',
                     'Collection', 0, 'Lung Cancer', 'Lung', '', '', ''),
                    ('MULTI', 'Multi', '', '', 'Collection', 0,
                     'Cancer A; Cancer B', 'Abdomen; Pelvis', '', '', ''),
                    ('GENERIC', 'Generic', '', '', 'Collection', 0,
                     'Various', 'Various', '', '', ''),
                    ('SCREEN', 'Screening cohort', '', '', 'Collection', 0,
                     'Breast Cancer', 'Breast',
                     'Women undergoing screening for cancer detection', '', ''),
                    ('SCREEN-MIXED', 'Screening mixed cohort', '', '',
                     'Collection', 0, 'Breast Cancer; Non-Cancer', 'Breast',
                     'Screening cases with positive and negative results', '', ''),
                    ('ACRIN-6698', 'ACRIN 6698/I-SPY2 Breast DWI', '', '',
                     'Collection', 0, 'Breast Cancer', 'Breast',
                     '406 women with invasive breast cancer were prospectively enrolled after screening for eligibility.',
                     '', ''),
                    ('IvyGAP', 'Ivy Glioblastoma Atlas Project', '', '',
                     'Collection', 0, 'Glioblastoma', 'Brain',
                     'Gene-expression primary screen of confirmed tumors',
                     '', ''),
                    ('RESULT', 'Result', '', '', 'Analysis Result', 0,
                     'Brain Cancer', 'Brain', '', '', '');
                """
            )
            snapshot_conn.commit()
            snapshot_conn.close()

            conn = CLINICAL.init_db(root / "clinical.sqlite", replace=True)
            for subject_id in ("SUB-1", "SUB-2"):
                conn.execute(
                    """INSERT INTO clinical_imaging_subjects
                       VALUES (?, 'TEST', ?, 'test')""",
                    (f"test:{subject_id.lower()}", subject_id),
                )
            for subject_id in ("POSITIVE", "UNKNOWN"):
                conn.execute(
                    """INSERT INTO clinical_imaging_subjects
                       VALUES (?, 'SCREEN', ?, 'test')""",
                    (f"screen:{subject_id.lower()}", subject_id),
                )
            conn.execute(
                """INSERT INTO clinical_imaging_subjects
                   VALUES ('screen-mixed:unknown', 'SCREEN-MIXED',
                           'MIXED-UNKNOWN', 'test')"""
            )
            conn.execute(
                """INSERT INTO clinical_imaging_subjects
                   VALUES ('acrin6698:subject-1', 'ACRIN-6698',
                           'ACRIN-6698-SUBJECT-1', 'test')"""
            )
            conn.execute(
                """INSERT INTO clinical_imaging_subjects
                   VALUES ('ivygap:w1', 'IvyGAP', 'W1', 'test')"""
            )
            CLINICAL.insert_source(
                conn,
                source_id="idc:test",
                source_kind="idc_clinical",
                short_title="TEST",
                source_signature_value="test",
            )
            CLINICAL.insert_row_and_facts(
                conn,
                source_id="idc:test",
                source_kind="idc_clinical",
                short_title="TEST",
                subject_id="SUB-1",
                table_name="test",
                row_number=1,
                row={"dicom_patient_id": "SUB-1", "diagnosis": "Adenocarcinoma"},
                facts=[
                    (
                        "primary_diagnosis",
                        "Adenocarcinoma",
                        "diagnosis",
                        None,
                    )
                ],
                has_imaging=True,
            )
            CLINICAL.insert_source(
                conn,
                source_id="idc:screen",
                source_kind="idc_clinical",
                short_title="SCREEN",
                source_signature_value="screen",
            )
            CLINICAL.insert_row_and_facts(
                conn,
                source_id="idc:screen",
                source_kind="idc_clinical",
                short_title="SCREEN",
                subject_id="POSITIVE",
                table_name="screen",
                row_number=1,
                row={"subject_id": "POSITIVE", "diagnosis": "Breast carcinoma"},
                facts=[
                    (
                        "primary_diagnosis",
                        "Breast carcinoma",
                        "diagnosis",
                        None,
                    )
                ],
                has_imaging=True,
            )

            result = CLINICAL.apply_wordpress_dataset_inferences(conn, snapshot)
            CLINICAL.materialize_subjects(conn)

            self.assertEqual(result["collections"], 7)
            self.assertEqual(result["eligible_labels"], 7)
            self.assertEqual(result["screening_reviews_required"], 1)
            self.assertEqual(result["screening_reviews_resolved"], 2)
            subjects = {
                row["subject_id"]: row
                for row in conn.execute(
                    """SELECT * FROM agent_clinical_subjects
                       WHERE short_title = 'TEST'"""
                )
            }
            self.assertEqual(
                subjects["SUB-1"]["primary_diagnosis"], "Adenocarcinoma"
            )
            self.assertEqual(subjects["SUB-1"]["primary_site"], "Lung")
            self.assertEqual(subjects["SUB-2"]["primary_diagnosis"], "Lung Cancer")
            self.assertEqual(subjects["SUB-2"]["primary_site"], "Lung")
            self.assertEqual(
                subjects["SUB-1"]["primary_diagnosis_is_inferred"], 0
            )
            self.assertEqual(subjects["SUB-1"]["primary_site_is_inferred"], 1)
            self.assertEqual(
                subjects["SUB-2"]["primary_diagnosis_is_inferred"], 1
            )
            inferred_fact = conn.execute(
                """SELECT evidence_scope, is_inferred
                   FROM agent_clinical_facts
                   WHERE short_title = 'TEST' AND subject_id = 'SUB-2'
                     AND concept = 'primary_diagnosis'"""
            ).fetchone()
            self.assertEqual(tuple(inferred_fact), ("dataset", 1))
            audit = conn.execute(
                """SELECT eligibility_reason, candidate_subjects,
                          subjects_applied, subjects_suppressed
                   FROM agent_clinical_dataset_inferences
                   WHERE short_title = 'TEST'
                     AND concept = 'primary_diagnosis'"""
            ).fetchone()
            self.assertEqual(tuple(audit), ("eligible", 2, 1, 0))
            screening_audit = conn.execute(
                """SELECT eligibility_reason, review_required, review_reason,
                          screening_signal, candidate_subjects,
                          subjects_applied, subjects_suppressed
                   FROM agent_clinical_dataset_inferences
                   WHERE short_title = 'SCREEN'
                     AND concept = 'primary_diagnosis'"""
            ).fetchone()
            self.assertEqual(
                tuple(screening_audit),
                (
                    "screening_review_required",
                    1,
                    "screening_single_diagnosis_without_non_cancer",
                    "short_title:SCREEN",
                    2,
                    0,
                    1,
                ),
            )
            self.assertEqual(
                conn.execute(
                    """SELECT primary_diagnosis FROM agent_clinical_subjects
                       WHERE short_title = 'SCREEN'
                         AND subject_id = 'POSITIVE'"""
                ).fetchone()[0],
                "Breast carcinoma",
            )
            self.assertEqual(
                conn.execute(
                    """SELECT COUNT(*) FROM clinical_facts
                       WHERE short_title = 'SCREEN'
                         AND source_kind = 'wordpress_dataset_inference'"""
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                conn.execute(
                    """SELECT COUNT(*) FROM clinical_build_warnings
                       WHERE short_title = 'SCREEN'
                         AND warning_type =
                             'screening_dataset_review_required'"""
                ).fetchone()[0],
                1,
            )
            acrin_audit = conn.execute(
                """SELECT eligibility_reason, review_required, review_reason,
                          review_evidence, subjects_applied
                   FROM agent_clinical_dataset_inferences
                   WHERE short_title = 'ACRIN-6698'
                     AND concept = 'primary_diagnosis'"""
            ).fetchone()
            self.assertEqual(acrin_audit["eligibility_reason"], "eligible")
            self.assertEqual(acrin_audit["review_required"], 0)
            self.assertEqual(
                acrin_audit["review_reason"],
                "screening_review_resolved_confirmed_diagnosis",
            )
            self.assertIn("406 women", acrin_audit["review_evidence"])
            self.assertEqual(acrin_audit["subjects_applied"], 1)
            acrin_subject = conn.execute(
                """SELECT primary_diagnosis, primary_site,
                          primary_diagnosis_is_inferred,
                          primary_site_is_inferred
                   FROM agent_clinical_subjects
                   WHERE short_title = 'ACRIN-6698'"""
            ).fetchone()
            self.assertEqual(
                tuple(acrin_subject),
                ("Breast Cancer", "Breast", 1, 1),
            )
            ivygap_subject = conn.execute(
                """SELECT primary_diagnosis, primary_site
                   FROM agent_clinical_subjects
                   WHERE short_title = 'IvyGAP'"""
            ).fetchone()
            self.assertEqual(tuple(ivygap_subject), ("Glioblastoma", "Brain"))
            ivygap_audit = conn.execute(
                """SELECT review_required, review_reason, review_evidence
                   FROM agent_clinical_dataset_inferences
                   WHERE short_title = 'IvyGAP'
                     AND concept = 'primary_diagnosis'"""
            ).fetchone()
            self.assertEqual(ivygap_audit["review_required"], 0)
            self.assertEqual(
                ivygap_audit["review_reason"],
                "screening_review_resolved_confirmed_diagnosis",
            )
            self.assertIn(
                "gene-expression experimental screens",
                ivygap_audit["review_evidence"],
            )
            self.assertEqual(
                conn.execute(
                    """SELECT subjects_suppressed
                       FROM agent_clinical_dataset_inferences
                       WHERE short_title = 'SCREEN'
                         AND concept = 'primary_site'"""
                ).fetchone()[0],
                2,
            )
            self.assertEqual(
                conn.execute(
                    """SELECT subjects_suppressed
                       FROM agent_clinical_dataset_inferences
                       WHERE short_title = 'SCREEN-MIXED'
                         AND concept = 'primary_site'"""
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                conn.execute(
                    """SELECT COUNT(*) FROM clinical_build_warnings
                       WHERE short_title = 'SCREEN-MIXED'
                         AND warning_type =
                           'dataset_site_inference_suppressed_without_diagnosis'"""
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                conn.execute(
                    """SELECT COUNT(*) FROM clinical_facts
                       WHERE short_title IN
                             ('MULTI', 'GENERIC', 'SCREEN-MIXED', 'RESULT')"""
                ).fetchone()[0],
                0,
            )
            conn.close()

    def test_victre_patient_ground_truth_classifies_mixed_synthetic_cohort(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            conn = CLINICAL.init_db(root / "clinical.sqlite", replace=True)
            index_rows = [
                {
                    "collection_id": "victre",
                    "PatientID": "101",
                    "PatientSex": "F",
                    "StudyDescription": "Simulated Digital Mammography",
                    "SeriesDescription": (
                        "mcgpu_image_pc_-101_crop.raw.gz-fatty_0000"
                    ),
                },
                {
                    "collection_id": "victre",
                    "PatientID": "202",
                    "PatientSex": "F",
                    "StudyDescription": "Simulated Digital Mammography",
                    "SeriesDescription": (
                        "mcgpu_image_pcl_202_crop.raw.gz-hetero_0000"
                    ),
                },
                {
                    "collection_id": "victre",
                    "PatientID": "303",
                    "PatientSex": "F",
                    "StudyDescription": "Simulated Digital Mammography",
                    "SeriesDescription": (
                        "mcgpu_image_pcl_-303_crop.raw.gz-dense_0000"
                    ),
                },
            ]
            artifacts = {
                "dense": self._victre_archive("dense", {"-303": ""}),
                "fatty": self._victre_archive("fatty", {}),
                "hetero": self._victre_archive(
                    "hetero",
                    {
                        "202": (
                            "1 2 3 0\n4 5 6 0\n7 8 9 1\n"
                            "10 11 12 1\n"
                        )
                    },
                ),
                "scattered": self._victre_archive("scattered", {}),
            }

            def fetcher(url: str, **_: object) -> bytes:
                if url == CLINICAL.VICTRE_LOCATION_README_URL:
                    return b"lesionFlag: 0 calcification, 1 mass"
                for density, archive_url in (
                    CLINICAL.VICTRE_LOCATION_ARCHIVE_URLS.items()
                ):
                    if url == archive_url:
                        return artifacts[density]
                raise AssertionError(url)

            result = CLINICAL.ingest_victre_external_clinical(
                conn,
                index_rows=index_rows,
                idc_version="v-test",
                fetcher=fetcher,
            )
            CLINICAL.materialize_subjects(conn)

            self.assertEqual(result["status"], "loaded")
            self.assertEqual(result["subjects"], 3)
            self.assertEqual(result["lesion_present_subjects"], 2)
            self.assertEqual(result["lesion_absent_subjects"], 1)
            self.assertEqual(result["cancer_subjects"], 1)
            self.assertEqual(result["non_cancer_subjects"], 1)
            self.assertEqual(result["unresolved_subject_ids"], ["303"])
            resolved = {
                row["subject_id"]: row
                for row in conn.execute(
                    """SELECT * FROM agent_clinical_subjects
                       WHERE short_title = 'VICTRE'"""
                )
            }
            self.assertEqual(resolved["101"]["primary_diagnosis"], "Non-Cancer")
            self.assertIsNone(resolved["101"]["primary_site"])
            self.assertEqual(resolved["202"]["primary_diagnosis"], "Breast Cancer")
            self.assertEqual(resolved["202"]["primary_site"], "Breast")
            self.assertIsNone(resolved["303"]["primary_diagnosis"])
            self.assertEqual(
                conn.execute(
                    """SELECT value_number FROM clinical_facts
                       WHERE short_title = 'VICTRE' AND subject_id = '202'
                         AND concept = 'microcalcification_count'"""
                ).fetchone()[0],
                2.0,
            )
            self.assertEqual(
                conn.execute(
                    """SELECT COUNT(*) FROM clinical_build_warnings
                       WHERE warning_type = 'victre_signal_location_conflict'"""
                ).fetchone()[0],
                1,
            )
            conn.close()

    def test_victre_screening_resolution_never_uses_dataset_diagnosis(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot = root / "snapshot.sqlite"
            snapshot_conn = sqlite3.connect(snapshot)
            snapshot_conn.executescript(
                """
                CREATE TABLE agent_datasets (
                    short_title TEXT, title TEXT, link TEXT, date_updated TEXT,
                    dataset_type TEXT, hidden INTEGER, cancer_types TEXT,
                    cancer_locations TEXT, summary TEXT, abstract TEXT,
                    detailed_description TEXT
                );
                INSERT INTO agent_datasets VALUES
                    ('VICTRE', 'VICTRE', '', '2026-01-01', 'Collection', 0,
                     'Breast Cancer', 'Breast',
                     'Virtual breast phantom trial', '', '');
                """
            )
            snapshot_conn.commit()
            snapshot_conn.close()
            conn = CLINICAL.init_db(root / "clinical.sqlite", replace=True)
            conn.execute(
                """INSERT INTO clinical_imaging_subjects VALUES
                   ('victre:unknown', 'VICTRE', 'UNKNOWN', 'test')"""
            )
            result = CLINICAL.apply_wordpress_dataset_inferences(conn, snapshot)
            audit = conn.execute(
                """SELECT eligibility_reason, review_required, review_reason,
                          subjects_applied, subjects_suppressed
                   FROM clinical_dataset_inferences
                   WHERE short_title = 'VICTRE'
                     AND concept = 'primary_diagnosis'"""
            ).fetchone()
            self.assertEqual(result["screening_reviews_resolved"], 1)
            self.assertEqual(
                tuple(audit),
                (
                    "screening_patient_level_only",
                    0,
                    "screening_review_resolved_patient_level_mixed_cohort",
                    0,
                    1,
                ),
            )
            self.assertEqual(
                conn.execute(
                    """SELECT COUNT(*) FROM clinical_facts
                       WHERE short_title = 'VICTRE'"""
                ).fetchone()[0],
                0,
            )
            conn.close()

    def test_permanent_screening_review_survives_wordpress_text_changes(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot = root / "snapshot.sqlite"
            snapshot_conn = sqlite3.connect(snapshot)
            snapshot_conn.executescript(
                """
                CREATE TABLE agent_datasets (
                    short_title TEXT, title TEXT, link TEXT, date_updated TEXT,
                    dataset_type TEXT, hidden INTEGER, cancer_types TEXT,
                    cancer_locations TEXT, summary TEXT, abstract TEXT,
                    detailed_description TEXT
                );
                INSERT INTO agent_datasets VALUES
                    ('EA1141', 'EA1141', '', '2026-01-01', 'Collection', 0,
                     'Breast Cancer', 'Breast', 'Updated page text', '', '');
                """
            )
            snapshot_conn.commit()
            snapshot_conn.close()
            conn = CLINICAL.init_db(root / "clinical.sqlite", replace=True)
            conn.execute(
                """INSERT INTO clinical_imaging_subjects VALUES
                   ('ea1141:unknown', 'EA1141', 'UNKNOWN', 'test')"""
            )
            result = CLINICAL.apply_wordpress_dataset_inferences(conn, snapshot)
            audit = conn.execute(
                """SELECT eligibility_reason, review_required,
                          screening_signal, subjects_applied
                   FROM clinical_dataset_inferences
                   WHERE short_title = 'EA1141'
                     AND concept = 'primary_site'"""
            ).fetchone()
            self.assertEqual(result["screening_reviews_required"], 1)
            self.assertEqual(
                tuple(audit),
                (
                    "screening_review_required",
                    1,
                    "curated:permanent_screening_review",
                    0,
                ),
            )
            self.assertEqual(
                conn.execute(
                    """SELECT COUNT(*) FROM clinical_facts
                       WHERE short_title = 'EA1141'"""
                ).fetchone()[0],
                0,
            )
            conn.close()

    def test_acrin_columns_map_to_precise_common_concepts(self) -> None:
        self.assertEqual(
            CLINICAL.concept_for_source_column("ACRIN-6698", "age"),
            "age_at_enrollment_years",
        )
        self.assertEqual(
            CLINICAL.concept_for_source_column("ACRIN-6698", "SBRgrade"),
            "grade",
        )
        self.assertEqual(
            CLINICAL.concept_for_source_column("ACRIN-6698", "pcr"),
            "response",
        )
        self.assertEqual(
            CLINICAL.choose_subject_column(
                ["I-SPY 2 Research ID", "TCIA PATIENT ID", "age"]
            ),
            "TCIA PATIENT ID",
        )
        self.assertIsNone(
            CLINICAL.choose_subject_column(
                [
                    "data dictionary for ACRIN_6698_Patient_Cohorts_ClinicalData file",
                    "Unnamed: 1",
                ]
            )
        )

    def test_ct_colonography_patient_histology_derivation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(
                Path(directory) / "ctc.sqlite", replace=True
            )
            for subject_id in (
                "MALIGNANT",
                "ADENOMA",
                "NEGATIVE",
                "OTHER",
                "NO-SPREADSHEET",
            ):
                conn.execute(
                    """INSERT INTO clinical_imaging_subjects
                       VALUES (?, 'CT COLONOGRAPHY', ?, 'test')""",
                    (f"ctcolonography:{subject_id.lower()}", subject_id),
                )
            CLINICAL.insert_source(
                conn,
                source_id="tcia-download:ctc:test",
                source_kind="tcia_clinical_download",
                short_title="CT COLONOGRAPHY",
                source_signature_value="test",
            )
            for row_number, (subject_id, facts) in enumerate(
                [
                    (
                        "MALIGNANT",
                        [
                            (
                                "lesion_histology_code",
                                "1",
                                "LESION 1.5",
                                None,
                            )
                        ],
                    ),
                    (
                        "ADENOMA",
                        [
                            (
                                "lesion_histology_code",
                                "13",
                                "LESION 1.5",
                                None,
                            )
                        ],
                    ),
                    (
                        "NEGATIVE",
                        [
                            (
                                "screening_result",
                                "No polyp found",
                                "download_title",
                                None,
                            )
                        ],
                    ),
                    (
                        "OTHER",
                        [
                            (
                                "lesion_histology_code",
                                "88",
                                "LESION 1.5",
                                None,
                            ),
                            (
                                "screening_result",
                                "No polyp found",
                                "download_title",
                                None,
                            ),
                        ],
                    ),
                ],
                start=1,
            ):
                CLINICAL.insert_row_and_facts(
                    conn,
                    source_id="tcia-download:ctc:test",
                    source_kind="tcia_clinical_download",
                    short_title="CT COLONOGRAPHY",
                    subject_id=subject_id,
                    table_name="test",
                    row_number=row_number,
                    row={"subject_id": subject_id},
                    facts=facts,
                    has_imaging=True,
                )

            result = (
                CLINICAL.derive_ct_colonography_patient_diagnoses(conn)
            )
            CLINICAL.materialize_subjects(conn)
            self.assertEqual(result["spreadsheet_subjects"], 4)
            self.assertEqual(result["classified_subjects"], 3)
            self.assertEqual(result["malignant_subjects"], 1)
            self.assertEqual(result["adenoma_subjects"], 1)
            self.assertEqual(result["negative_screening_subjects"], 1)
            self.assertEqual(result["indeterminate_subjects"], 1)
            self.assertEqual(result["imaging_without_spreadsheet"], 1)
            diagnoses = dict(
                conn.execute(
                    """SELECT subject_id, primary_diagnosis
                       FROM agent_clinical_subjects
                       WHERE short_title = 'CT COLONOGRAPHY'"""
                )
            )
            self.assertEqual(diagnoses["MALIGNANT"], "Adenocarcinoma")
            self.assertEqual(diagnoses["ADENOMA"], "Tubular adenoma")
            self.assertEqual(diagnoses["NEGATIVE"], "Non-Cancer")
            self.assertIsNone(diagnoses["OTHER"])
            conn.close()

    def test_ct_colonography_workbook_fields_are_recognized(self) -> None:
        facts = CLINICAL.ct_colonography_workbook_facts(
            "CT COLONOGRAPHY",
            "Polyp Descriptions - Large 10mm",
            {
                "TCIA Number": "SUB-1",
                "LESION 1.5": 1,
                "2.5": 13,
            },
        )
        self.assertIn(
            ("lesion_histology", "Adenocarcinoma", "LESION 1.5", None),
            facts,
        )
        self.assertIn(
            ("lesion_histology_code", "13", "2.5", None),
            facts,
        )
        negative_facts = CLINICAL.ct_colonography_workbook_facts(
            "CT COLONOGRAPHY",
            "Polyp Descriptions - No polyp found",
            {"TCIA Patient ID": "SUB-2"},
        )
        self.assertEqual(
            negative_facts,
            [
                (
                    "screening_result",
                    "No polyp found",
                    "download_title",
                    None,
                )
            ],
        )
        self.assertEqual(
            CLINICAL.choose_subject_column(["TCIA Number", "LESION 1.5"]),
            "TCIA Number",
        )
        self.assertTrue(
            CLINICAL.is_clinical_download(
                {
                    "download_title": "Polyp Descriptions - No polyp found",
                    "download_types": '["Image Annotations"]',
                    "data_types": '["Classification"]',
                    "description": "",
                }
            )
        )

    def test_ea1141_patient_screening_and_pathology_derivation(self) -> None:
        self.assertEqual(
            CLINICAL.choose_subject_column(["AGE", "SUBJECT_DE"]),
            "SUBJECT_DE",
        )
        self.assertEqual(
            CLINICAL.normalize_official_subject_id("EA1141", "1180574"),
            "ea1141-1180574",
        )
        decoded = CLINICAL.ea1141_workbook_facts(
            "EA1141",
            {
                "SUBJECT_DE": "POSITIVE",
                "AGE": "55",
                "SEX": "1",
                "RACE": "5",
                "ETHNICITY": "2",
                "YEAR0_SENSSPEC_REFSTD": "1",
                "MRI_LESIONOUTCOME_YR0": "Invasive",
                "MRI_LESIONOUTCOMEDETAIL_YR0": (
                    "Invasive (infiltrating) ductal carcinoma"
                ),
                "MRI_COREPATH_GRADE_YR0": "3",
                "MRI_SURGPATH_GRADE_YR0": "2",
            },
        )
        self.assertIn(
            ("sex_at_birth", "Female", "SEX", None),
            decoded,
        )
        self.assertIn(("race", "White", "RACE", None), decoded)
        self.assertIn(
            ("ethnicity", "Not Hispanic/Latino", "ETHNICITY", None),
            decoded,
        )
        self.assertIn(
            (
                "age_at_enrollment_years",
                "55",
                "AGE",
                None,
            ),
            decoded,
        )
        self.assertIn(
            (
                "screening_result",
                "Positive",
                "YEAR0_SENSSPEC_REFSTD",
                None,
            ),
            decoded,
        )

        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(
                Path(directory) / "ea1141.sqlite", replace=True
            )
            for subject_id in (
                "POSITIVE",
                "NEGATIVE",
                "WITHDRAWN",
                "MISSING",
            ):
                conn.execute(
                    """INSERT INTO clinical_imaging_subjects
                       VALUES (?, 'EA1141', ?, 'test')""",
                    (f"ea1141:{subject_id.lower()}", subject_id),
                )
            CLINICAL.insert_source(
                conn,
                source_id="tcia-download:ea1141:test",
                source_kind="tcia_clinical_download",
                short_title="EA1141",
                source_signature_value="test",
            )
            screening = {
                "POSITIVE": "Positive",
                "NEGATIVE": "Negative",
                "WITHDRAWN": "Withdrawn",
                "MISSING": "Missing",
            }
            for row_number, (subject_id, value) in enumerate(
                screening.items(), start=1
            ):
                CLINICAL.insert_row_and_facts(
                    conn,
                    source_id="tcia-download:ea1141:test",
                    source_kind="tcia_clinical_download",
                    short_title="EA1141",
                    subject_id=subject_id,
                    table_name="12month",
                    row_number=row_number,
                    row={"SUBJECT_DE": subject_id},
                    facts=[
                        (
                            "screening_result",
                            value,
                            "YEAR0_SENSSPEC_REFSTD",
                            None,
                        )
                    ],
                    has_imaging=True,
                )
            CLINICAL.insert_row_and_facts(
                conn,
                source_id="tcia-download:ea1141:test",
                source_kind="tcia_clinical_download",
                short_title="EA1141",
                subject_id="POSITIVE",
                table_name="mri_lesions",
                row_number=1,
                row={"SUBJECT_DE": "POSITIVE"},
                facts=[
                    (
                        "lesion_outcome",
                        "Invasive",
                        "MRI_LESIONOUTCOME_YR0",
                        None,
                    ),
                    (
                        "lesion_outcome_detail",
                        "Invasive (infiltrating) ductal carcinoma",
                        "MRI_LESIONOUTCOMEDETAIL_YR0",
                        None,
                    ),
                    (
                        "tumor_grade_core_code",
                        "3",
                        "MRI_COREPATH_GRADE_YR0",
                        None,
                    ),
                    (
                        "tumor_grade_surgical_code",
                        "2",
                        "MRI_SURGPATH_GRADE_YR0",
                        None,
                    ),
                ],
                has_imaging=True,
            )

            result = CLINICAL.derive_ea1141_patient_diagnoses(conn)
            CLINICAL.materialize_subjects(conn)
            self.assertEqual(result["official_subjects"], 4)
            self.assertEqual(result["classified_subjects"], 2)
            self.assertEqual(result["positive_subjects"], 1)
            self.assertEqual(result["negative_subjects"], 1)
            self.assertEqual(result["withdrawn_subjects"], 1)
            self.assertEqual(result["missing_subjects"], 1)
            subjects = {
                row["subject_id"]: row
                for row in conn.execute(
                    """SELECT * FROM agent_clinical_subjects
                       WHERE short_title = 'EA1141'"""
                )
            }
            self.assertEqual(
                subjects["POSITIVE"]["primary_diagnosis"],
                "Invasive (infiltrating) ductal carcinoma",
            )
            self.assertEqual(subjects["POSITIVE"]["primary_site"], "Breast")
            self.assertEqual(subjects["POSITIVE"]["grade"], "Grade II")
            self.assertEqual(
                subjects["NEGATIVE"]["primary_diagnosis"],
                "Non-Cancer",
            )
            self.assertIsNone(subjects["WITHDRAWN"]["primary_diagnosis"])
            self.assertIsNone(subjects["MISSING"]["primary_diagnosis"])
            conn.close()

    def test_hnscc_official_patient_union_and_columns(self) -> None:
        csv_id = "TCIA Radiomics dummy ID of To_Submit_Final"
        self.assertEqual(
            CLINICAL.choose_subject_column([csv_id, "Gender"]),
            csv_id,
        )
        self.assertEqual(
            CLINICAL.concept_for_source_column(
                "HNSCC", "Cancer subsite of origin"
            ),
            "primary_site",
        )
        self.assertEqual(
            CLINICAL.concept_for_source_column(
                "HNSCC", "AJCC Stage (7th edition)"
            ),
            "stage",
        )
        self.assertEqual(
            CLINICAL.hnscc_workbook_facts(
                "HNSCC",
                {"TCIA PatientID": "HNSCC-01-0001", "Histology": "SCC"},
            ),
            [
                (
                    "primary_diagnosis",
                    "Head and Neck Squamous Cell Carcinoma",
                    "Histology",
                    None,
                )
            ],
        )
        self.assertFalse(
            CLINICAL.is_clinical_download(
                {
                    "download_title": (
                        "Oropharyngeal-Radiomics-Outcomes Images"
                    ),
                    "download_types": '["Radiology Images"]',
                    "data_types": '["CT","RTSTRUCT"]',
                    "file_types": '["DICOM"]',
                    "description": "",
                }
            )
        )

        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(
                Path(directory) / "hnscc.sqlite", replace=True
            )
            sources = [
                (
                    "tcia-download:hnscc:atlas",
                    (
                        "https://www.cancerimagingarchive.net/wp-content/"
                        "uploads/HNSCC-MDA-Data_update_20240514.xlsx"
                    ),
                    range(1, 216),
                ),
                (
                    "tcia-download:hnscc:radiomics",
                    (
                        "https://www.cancerimagingarchive.net/wp-content/"
                        "uploads/"
                        "Radiomics_Outcome_Prediction_in_OPC_ASRM_corrected.csv"
                    ),
                    range(136, 628),
                ),
            ]
            for source_id, source_url, subjects in sources:
                CLINICAL.insert_source(
                    conn,
                    source_id=source_id,
                    source_kind="tcia_clinical_download",
                    short_title="HNSCC",
                    source_signature_value=source_id,
                    source_url=source_url,
                )
                for row_number, number in enumerate(subjects, start=1):
                    subject_id = f"HNSCC-01-{number:04d}"
                    CLINICAL.insert_row_and_facts(
                        conn,
                        source_id=source_id,
                        source_kind="tcia_clinical_download",
                        short_title="HNSCC",
                        subject_id=subject_id,
                        table_name="test",
                        row_number=row_number,
                        row={"subject_id": subject_id},
                        facts=[],
                        has_imaging=False,
                    )

            CLINICAL.insert_source(
                conn,
                source_id="dicom:hnscc:legacy-extra",
                source_kind="dicom",
                short_title="HNSCC",
                source_signature_value="legacy-extra",
            )
            CLINICAL.insert_row_and_facts(
                conn,
                source_id="dicom:hnscc:legacy-extra",
                source_kind="dicom",
                short_title="HNSCC",
                subject_id="HNSCC-01-9999",
                table_name="legacy.idc_index",
                row_number=1,
                row={"subject_id": "HNSCC-01-9999"},
                facts=[],
                has_imaging=True,
            )
            conn.execute(
                """INSERT INTO clinical_imaging_subjects
                   (subject_key, short_title, subject_id, imaging_source)
                   VALUES (?, 'HNSCC', 'HNSCC-01-9999', 'legacy_idc_index')""",
                (
                    conn.execute(
                        """SELECT subject_key FROM clinical_rows
                           WHERE subject_id = 'HNSCC-01-9999'"""
                    ).fetchone()[0],
                ),
            )

            result = CLINICAL.promote_hnscc_official_cohort(conn)
            self.assertEqual(result["atlas_subjects"], 215)
            self.assertEqual(result["radiomics_subjects"], 492)
            self.assertEqual(result["overlap_subjects"], 80)
            self.assertEqual(result["union_subjects"], 627)
            self.assertEqual(result["promoted_imaging_subjects"], 627)
            self.assertEqual(
                conn.execute(
                    """SELECT COUNT(*) FROM clinical_imaging_subjects
                       WHERE short_title = 'HNSCC'"""
                ).fetchone()[0],
                627,
            )
            self.assertEqual(
                conn.execute(
                    """SELECT COUNT(*) FROM clinical_rows
                       WHERE short_title = 'HNSCC' AND has_imaging = 1"""
                ).fetchone()[0],
                707,
            )
            self.assertEqual(
                conn.execute(
                    """SELECT has_imaging FROM clinical_rows
                       WHERE subject_id = 'HNSCC-01-9999'"""
                ).fetchone()[0],
                0,
            )
            conn.close()

    def test_hungarian_colorectal_icd10_and_pathdb_crosscheck(self) -> None:
        self.assertIsNone(CLINICAL.choose_subject_column(["ID", "Age"]))
        self.assertEqual(
            CLINICAL.choose_subject_column(
                ["ID", "Age"], "Hungarian-Colorectal-Screening"
            ),
            "ID",
        )
        malignant = CLINICAL.hungarian_colorectal_workbook_facts(
            "Hungarian-Colorectal-Screening",
            {"ID": "1", "ICD10_health_status": "C18800"},
        )
        self.assertIn(
            ("icd10_code", "C18800", "ICD10_health_status", None),
            malignant,
        )
        self.assertIn(
            (
                "primary_diagnosis",
                "Malignant neoplasm of colon",
                "ICD10_health_status",
                None,
            ),
            malignant,
        )
        benign = CLINICAL.hungarian_colorectal_workbook_facts(
            "Hungarian-Colorectal-Screening",
            {"ID": "2", "ICD10_health_status": "D12600"},
        )
        self.assertIn(
            (
                "screening_result",
                "Non-malignant finding",
                "ICD10_health_status",
                None,
            ),
            benign,
        )
        indeterminate = CLINICAL.hungarian_colorectal_workbook_facts(
            "Hungarian-Colorectal-Screening",
            {"ID": "3", "ICD10_health_status": "R8990"},
        )
        self.assertIn(
            (
                "screening_result",
                "Indeterminate",
                "ICD10_health_status",
                None,
            ),
            indeterminate,
        )
        self.assertFalse(
            any(fact[0] == "primary_diagnosis" for fact in indeterminate)
        )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot = root / "snapshot.sqlite"
            snapshot_conn = sqlite3.connect(snapshot)
            snapshot_conn.execute(
                """CREATE TABLE agent_pathdb_slides (
                       collection TEXT, patient_id TEXT, slide_id TEXT
                   )"""
            )
            snapshot_conn.executemany(
                """INSERT INTO agent_pathdb_slides VALUES
                   ('Hungarian-Colorectal-Screening', ?, ?)""",
                [(str(number), f"slide-{number}") for number in range(1, 201)],
            )
            snapshot_conn.executemany(
                """INSERT INTO agent_pathdb_slides VALUES
                   ('Hungarian-Colorectal-Screening', ?, ?)""",
                [
                    (f"{number}_zoom_2", f"tile-{tile}")
                    for number in range(1, 201)
                    for tile in range(2)
                ],
            )
            snapshot_conn.commit()
            snapshot_conn.close()

            conn = CLINICAL.init_db(root / "clinical.sqlite", replace=True)
            source_id = "tcia-download:hungarian:test"
            CLINICAL.insert_source(
                conn,
                source_id=source_id,
                source_kind="tcia_clinical_download",
                short_title="Hungarian-Colorectal-Screening",
                source_signature_value="test",
            )
            categories = (
                ["C18"] * 35
                + ["C20"]
                + ["C76"] * 3
                + ["D12"] * 66
                + ["K52"] * 8
                + ["K62"] * 6
                + ["K63"] * 67
                + ["R89"] * 14
            )
            for number, category in enumerate(categories, start=1):
                mapping = CLINICAL.HUNGARIAN_COLORECTAL_ICD10[category]
                facts = [
                    ("icd10_category", category, "ICD10_health_status", None),
                    (
                        "screening_result",
                        mapping["screening_result"],
                        "ICD10_health_status",
                        None,
                    ),
                ]
                if mapping["diagnosis"]:
                    facts.append(
                        (
                            "primary_diagnosis",
                            mapping["diagnosis"],
                            "ICD10_health_status",
                            None,
                        )
                    )
                CLINICAL.insert_row_and_facts(
                    conn,
                    source_id=source_id,
                    source_kind="tcia_clinical_download",
                    short_title="Hungarian-Colorectal-Screening",
                    subject_id=str(number),
                    table_name="clinical.csv",
                    row_number=number,
                    row={"ID": number},
                    facts=facts,
                    has_imaging=False,
                )

            result = CLINICAL.promote_and_audit_hungarian_colorectal_cohort(
                conn, snapshot
            )
            self.assertEqual(result["official_subjects"], 200)
            self.assertEqual(result["pathdb_subjects"], 200)
            self.assertEqual(result["official_pathdb_overlap"], 200)
            self.assertEqual(result["malignant_subjects"], 39)
            self.assertEqual(result["nonmalignant_subjects"], 147)
            self.assertEqual(result["indeterminate_subjects"], 14)
            self.assertEqual(result["unmapped_subjects"], 0)
            self.assertEqual(result["promoted_imaging_subjects"], 200)
            self.assertEqual(
                conn.execute(
                    """SELECT COUNT(*) FROM clinical_imaging_subjects
                       WHERE short_title =
                             'Hungarian-Colorectal-Screening'"""
                ).fetchone()[0],
                200,
            )
            warning_row = conn.execute(
                """SELECT warning_type FROM clinical_build_warnings
                   WHERE short_title = 'Hungarian-Colorectal-Screening'"""
            ).fetchone()
            self.assertEqual(
                warning_row[0],
                "hungarian_colorectal_icd10_indeterminate",
            )
            conn.close()

    def test_ivygap_allen_rows_match_tcia_manifest_subjects(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot = root / "snapshot.sqlite"
            snapshot_conn = sqlite3.connect(snapshot)
            snapshot_conn.executescript(
                """
                CREATE TABLE agent_datasets (
                    short_title TEXT, title TEXT, date_updated TEXT,
                    hidden INTEGER, dataset_type TEXT
                );
                INSERT INTO agent_datasets VALUES
                    ('IvyGAP', 'Ivy Glioblastoma Atlas Project',
                     '2026-03-26', 0, 'Collection');
                CREATE TABLE agent_current_downloads (
                    short_title TEXT, hidden INTEGER, download_url TEXT,
                    date_updated TEXT, download_id TEXT
                );
                INSERT INTO agent_current_downloads VALUES
                    ('IvyGAP', 0,
                     'https://example.test/GC_manifest_IvyGAP.csv',
                     '2026-03-26', 'manifest');
                """
            )
            snapshot_conn.commit()
            snapshot_conn.close()

            tumor_csv = b"""donor_id,tumor_name,molecular_subtype,extent_of_resection,surgery,mgmt_methylation,survival_days,egfr_amplification,initial_kps,age_in_years
1,W1-1-2,Classical,Complete,primary,No,105,Yes,100,66 yrs
2,W22-1-1,"Classical, Neural",Complete,primary,Yes,,Yes,90,52 yrs
3,W22-2-1,Neural,Complete,recurrent,,,Yes,90,52 yrs
4,W27-2-1,Classical,Complete,recurrent,No,72,,90,64 yrs
"""
            manifest_csv = b"""Participant ID,File ID
W1,file-1
W22,file-2
"""
            original_fetch = CLINICAL.fetch_url

            def fake_fetch(url: str, *, timeout: int, max_bytes: int) -> bytes:
                del timeout, max_bytes
                return (
                    manifest_csv
                    if "GC_manifest" in url
                    else tumor_csv
                )

            CLINICAL.fetch_url = fake_fetch
            try:
                conn = CLINICAL.init_db(
                    root / "clinical.sqlite", replace=True
                )
                result = CLINICAL.ingest_ivygap_external_clinical(
                    conn,
                    snapshot,
                    no_fetch=False,
                    timeout=30,
                    max_bytes=1024 * 1024,
                )
            finally:
                CLINICAL.fetch_url = original_fetch

            self.assertEqual(result["status"], "loaded")
            self.assertEqual(result["allen_tumor_rows"], 4)
            self.assertEqual(result["allen_subjects"], 3)
            self.assertEqual(result["tcia_manifest_subjects"], 2)
            self.assertEqual(result["matched_tumor_rows"], 3)
            self.assertEqual(result["matched_subjects"], 2)
            self.assertEqual(result["external_only_subjects"], ["W27"])
            self.assertEqual(result["manifest_only_subjects"], [])
            self.assertEqual(result["multiple_tumor_subjects"], ["W22"])
            self.assertEqual(result["promoted_imaging_subjects"], 2)
            self.assertEqual(
                conn.execute(
                    """SELECT COUNT(*) FROM clinical_rows
                       WHERE short_title = 'IvyGAP'"""
                ).fetchone()[0],
                3,
            )
            self.assertEqual(
                conn.execute(
                    """SELECT COUNT(*) FROM clinical_rows
                       WHERE short_title = 'IvyGAP'
                         AND subject_id = 'W27'"""
                ).fetchone()[0],
                0,
            )
            ages = dict(
                conn.execute(
                    """SELECT subject_id, value_number FROM clinical_facts
                       WHERE short_title = 'IvyGAP'
                         AND concept = 'age_at_diagnosis'"""
                )
            )
            self.assertEqual(ages, {"W1": 66.0, "W22": 52.0})
            self.assertEqual(
                conn.execute(
                    """SELECT COUNT(DISTINCT value_normalized)
                       FROM clinical_facts
                       WHERE short_title = 'IvyGAP'
                         AND subject_id = 'W22'
                         AND concept = 'molecular_subtype'"""
                ).fetchone()[0],
                2,
            )
            conn.close()

    def test_shared_idc_table_is_partitioned_by_imaging_collection(self) -> None:
        class FakeIDCClient:
            clinical_index = CLINICAL.SimpleFrame(
                ["collection_id", "short_table_name", "column", "column_label", "values"],
                [
                    {
                        "collection_id": collection,
                        "short_table_name": "shared_qa",
                        "column": column,
                        "column_label": label,
                        "values": [],
                    }
                    for collection in ("test", "test2")
                    for column, label in (
                        ("dicom_patient_id", "idc_provenance_dicom_patient_id"),
                        ("grade", "Grade"),
                    )
                ],
            )
            index = CLINICAL.SimpleFrame(
                ["collection_id", "PatientID"],
                [
                    {"collection_id": "test", "PatientID": "SUB-1"},
                    {"collection_id": "test2", "PatientID": "SUB-2"},
                    {
                        "collection_id": "imaging_only",
                        "PatientID": "IMG-1",
                    },
                ],
            )

            @staticmethod
            def get_idc_version() -> str:
                return "v-test"

            @staticmethod
            def fetch_index(name: str) -> None:
                pass

            @staticmethod
            def get_clinical_table(name: str):
                return CLINICAL.SimpleFrame(
                    ["dicom_patient_id", "grade"],
                    [
                        {"dicom_patient_id": "SUB-1", "grade": "1"},
                        {"dicom_patient_id": "SUB-2", "grade": "2"},
                    ],
                )

        with tempfile.TemporaryDirectory() as directory:
            conn = CLINICAL.init_db(Path(directory) / "shared.sqlite", replace=True)
            result = CLINICAL.ingest_idc_clinical(
                conn,
                allowed_short_titles={"TEST", "TEST2", "IMAGING-ONLY"},
                previous_db=None,
                refresh=False,
                no_fetch=False,
                client=FakeIDCClient(),
            )
            self.assertEqual(result["tables"], 2)
            self.assertEqual(result["rows"], 2)
            counts = dict(
                conn.execute(
                    """SELECT short_title, row_count
                       FROM clinical_idc_tables ORDER BY short_title"""
                )
            )
            self.assertEqual(counts, {"TEST": 1, "TEST2": 1})
            self.assertEqual(
                conn.execute(
                    """SELECT COUNT(*) FROM clinical_imaging_subjects
                       WHERE short_title = 'IMAGING-ONLY'"""
                ).fetchone()[0],
                1,
            )
            conn.close()

    def test_idc_content_identity_is_stable_across_package_versions(self) -> None:
        class FakeIDCClient:
            def __init__(self, package: str, subjects=("HCC_001",)) -> None:
                self.indices_data_dir = f"/tmp/idc-index-data/{package}"
                self.subjects = subjects
                self.clinical_index = CLINICAL.SimpleFrame(
                    ["collection_id", "short_table_name", "column", "column_label", "values"],
                    [
                        {"collection_id": "hcc_tace_seg", "short_table_name": "hcc_tace_seg_clinical", "column": "dicom_patient_id", "column_label": "idc_provenance_dicom_patient_id", "values": []},
                        {"collection_id": "hcc_tace_seg", "short_table_name": "hcc_tace_seg_clinical", "column": "pathology", "column_label": "pathological grading (differentiation)", "values": []},
                    ],
                )
                self.index = CLINICAL.SimpleFrame(
                    ["collection_id", "PatientID"],
                    [{"collection_id": "hcc_tace_seg", "PatientID": "HCC_001"}],
                )

            @staticmethod
            def get_idc_version() -> str:
                return "v24"

            @staticmethod
            def fetch_index(name: str) -> None:
                if name != "clinical_index":
                    raise AssertionError(name)

            def get_clinical_table(self, name: str):
                return CLINICAL.SimpleFrame(
                    ["dicom_patient_id", "pathology"],
                    [
                        {"dicom_patient_id": subject, "pathology": "Well differentiated"}
                        for subject in self.subjects
                    ],
                )

        observed = []
        with tempfile.TemporaryDirectory() as directory:
            for package in ("24.2.0", "24.2.2"):
                conn = CLINICAL.init_db(
                    Path(directory) / f"clinical-{package}.sqlite", replace=True
                )
                result = CLINICAL.ingest_idc_clinical(
                    conn,
                    allowed_short_titles={"HCC-TACE-Seg"},
                    previous_db=None,
                    refresh=False,
                    no_fetch=False,
                    client=FakeIDCClient(package),
                )
                source = conn.execute(
                    """SELECT source_signature,artifact_sha256
                       FROM clinical_sources WHERE source_kind='idc_clinical'"""
                ).fetchone()
                fact_id = conn.execute("SELECT fact_id FROM clinical_facts").fetchone()[0]
                observed.append((tuple(source), fact_id))
                self.assertEqual(result["idc_logical_version"], "v24")
                self.assertEqual(result["idc_package_version"], package)
                conn.close()
            source_id = "idc-clinical:hcctaceseg:hcc_tace_seg_clinical"
            table_name = "hcc_tace_seg_clinical"
            legacy_path = Path(directory) / "legacy.sqlite"
            concept = CLINICAL.concept_for_source_column(
                "HCC-TACE-Seg", "pathology", "pathological grading (differentiation)",
            )
            with CLINICAL.init_db(legacy_path, replace=True) as legacy:
                CLINICAL.insert_source(
                    legacy, source_id=source_id, source_kind="idc_clinical",
                    short_title="HCC-TACE-Seg", source_signature_value="legacy",
                )
                for number, subject in enumerate(("HCC_001", "HCC_002", "HCC_001"), start=2):
                    CLINICAL.insert_row_and_facts(
                        legacy, source_id=source_id, source_kind="idc_clinical",
                        short_title="HCC-TACE-Seg", subject_id=subject,
                        table_name=table_name, row_number=number,
                        row={"dicom_patient_id": subject, "pathology": "Well differentiated"},
                        facts=[(concept, "Well differentiated", "pathology", None)],
                    )
                old_ids = {row[0] for row in legacy.execute("SELECT source_row_id FROM clinical_rows")}
                old_facts = {tuple(row) for row in legacy.execute("SELECT subject_id, fact_id FROM clinical_facts")}
            resolved = []
            for order in (("HCC_002", "HCC_001", "HCC_001", "HCC_001"),
                          ("HCC_001", "HCC_002", "HCC_001", "HCC_001")):
                current = CLINICAL.init_db(Path(":memory:"), replace=False)
                self.addCleanup(current.close)
                result = CLINICAL.ingest_idc_clinical(
                    current, allowed_short_titles={"HCC-TACE-Seg"}, previous_db=legacy_path,
                    refresh=True, no_fetch=False, client=FakeIDCClient("24.2.2", order),
                )
                self.assertEqual(result["rows"], 4)
                self.assertEqual(
                    tuple(row[0] for row in current.execute("SELECT subject_id FROM clinical_rows ORDER BY row_number")),
                    order,
                )
                row_ids = {row[0] for row in current.execute("SELECT source_row_id FROM clinical_rows")}
                self.assertEqual(len(row_ids), 4)
                self.assertTrue(old_ids < row_ids)
                resolved.append({tuple(row) for row in current.execute("SELECT subject_id, fact_id FROM clinical_facts")})
                self.assertTrue(old_facts < resolved[-1])
            self.assertEqual(resolved[0], resolved[1])
        self.assertEqual(observed[0], observed[1])

    def test_idc_reviewed_aliases_keep_clinical_ids_and_raw_source_rows(self) -> None:
        cases = [
            (
                "CBIS-DDSM", "cbis_ddsm", "cbis_ddsm_calc_case_description_test_set",
                "P_00038", "Calc-Test_P_00038_LEFT_CC_1",
                {"patient_id": "P_00038", "image_file_path": "Calc-Test_P_00038_LEFT_CC/study/series/file.dcm"},
                "pathology", "pathological grading (differentiation)",
                "Well differentiated", "Poorly differentiated",
            ),
            (
                "ACRIN-FLT-Breast", "acrin_flt_breast", "acrin_flt_breast_A0",
                "ACRIN-FLT_Breast_016", "ACRIN-FLT-Breast_016", {"cn": "16"},
                "entryage", "age at enrollment", "52", "55",
            ),
        ]
        with tempfile.TemporaryDirectory() as directory:
            for title, collection, table, case_id, alias, fields, column, label, value, changed_value in cases:
                with self.subTest(dataset=title):
                    class Client:
                        indices_data_dir = "/tmp/idc-index-data/26.0.0"
                        clinical_index = CLINICAL.SimpleFrame(
                            ["collection_id", "short_table_name", "column", "column_label"],
                            [{"collection_id": collection, "short_table_name": table,
                              "column": column, "column_label": label}],
                        )
                        index = CLINICAL.SimpleFrame(
                            ["collection_id", "PatientID"], [{"collection_id": collection, "PatientID": alias}],
                        )

                        def __init__(self, raw_id, source_value):
                            self.row = {**fields, "dicom_patient_id": raw_id, column: source_value}

                        def get_idc_version(self):
                            return "v26"

                        def fetch_index(self, _name):
                            pass

                        def get_clinical_table(self, _table_name):
                            return CLINICAL.SimpleFrame(list(self.row), [self.row])

                    prior_path = Path(directory) / f"{collection}.sqlite"
                    baseline = CLINICAL.init_db(prior_path, replace=True)
                    with baseline:
                        CLINICAL.ingest_idc_clinical(
                            baseline, allowed_short_titles={title}, previous_db=None,
                            refresh=True, no_fetch=False, client=Client(case_id, value),
                        )
                    expected = [tuple(row) for row in baseline.execute(
                        "SELECT fact_id, subject_id, value_text FROM clinical_facts"
                    )]
                    self.assertTrue(expected)
                    baseline.close()
                    live = CLINICAL.init_db(Path(":memory:"), replace=False)
                    self.addCleanup(live.close)
                    CLINICAL.ingest_idc_clinical(
                        live, allowed_short_titles={title}, previous_db=prior_path,
                        refresh=True, no_fetch=False, client=Client(alias, value),
                    )
                    self.assertEqual([tuple(row) for row in live.execute(
                        "SELECT fact_id, subject_id, value_text FROM clinical_facts"
                    )], expected)
                    self.assertEqual(live.execute(
                        "SELECT json_extract(row_json, '$.dicom_patient_id') FROM clinical_rows"
                    ).fetchone()[0], alias)
                    changed = CLINICAL.init_db(Path(":memory:"), replace=False)
                    self.addCleanup(changed.close)
                    CLINICAL.ingest_idc_clinical(
                        changed, allowed_short_titles={title}, previous_db=prior_path,
                        refresh=True, no_fetch=False, client=Client(alias, changed_value),
                    )
                    found = changed.execute(
                        "SELECT fact_id, subject_id, value_text FROM clinical_facts"
                    ).fetchone()
                    self.assertNotEqual(found[0], expected[0][0])
                    self.assertEqual(tuple(found)[1:], (case_id, changed_value))

    def test_idc_reviewed_aliases_require_the_source_case_and_remain_dataset_scoped(self) -> None:
        mapping = CLINICAL.idc_reviewed_clinical_id
        cbis = {
            "patient_id": "P_00038", "dicom_patient_id": "Calc-Test_P_00039_LEFT_CC_1",
            "image_file_path": "Calc-Test_P_00038_LEFT_CC/study/series/file.dcm",
        }
        flt = {"dicom_patient_id": "ACRIN-FLT-Breast_016", "cn": "17"}
        self.assertIsNone(mapping("CBIS-DDSM", "cbis_ddsm_calc_case_description_test_set", cbis))
        self.assertIsNone(mapping("ACRIN-FLT-Breast", "acrin_flt_breast_A0", flt))
        self.assertIsNone(mapping("Other", "acrin_flt_breast_A0", {**flt, "cn": "16"}))

    def test_idc_dictionary_lineage_and_image_linked_view(self) -> None:
        class FakeIDCClient:
            def __init__(self) -> None:
                self.clinical_index = CLINICAL.SimpleFrame(
                    [
                        "collection_id",
                        "short_table_name",
                        "column",
                        "column_label",
                        "values",
                    ],
                    [
                        {
                            "collection_id": "test",
                            "short_table_name": "test_prsn",
                            "column": "dicom_patient_id",
                            "column_label": "idc_provenance_dicom_patient_id",
                            "values": [],
                        },
                        {
                            "collection_id": "test",
                            "short_table_name": "test_prsn",
                            "column": "gender",
                            "column_label": "Gender",
                            "values": [
                                {"option_code": "1.0", "option_description": "Male"},
                                {"option_code": "2.0", "option_description": "Female"},
                            ],
                        },
                    ],
                )
                self.index = CLINICAL.SimpleFrame(
                    ["collection_id", "PatientID"],
                    [{"collection_id": "test", "PatientID": "SUB-1"}],
                )

            @staticmethod
            def get_idc_version() -> str:
                return "v-test"

            @staticmethod
            def fetch_index(name: str) -> None:
                if name != "clinical_index":
                    raise AssertionError(name)

            @staticmethod
            def get_clinical_table(name: str):
                if name != "test_prsn":
                    raise AssertionError(name)
                return CLINICAL.SimpleFrame(
                    ["dicom_patient_id", "gender"],
                    [
                        {"dicom_patient_id": "SUB-1", "gender": 2},
                        {"dicom_patient_id": "SUB-2", "gender": 1},
                    ],
                )

        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "idc.sqlite"
            conn = CLINICAL.init_db(db, replace=True)
            result = CLINICAL.ingest_idc_clinical(
                conn,
                allowed_short_titles={"TEST"},
                previous_db=None,
                refresh=False,
                no_fetch=False,
                client=FakeIDCClient(),
            )
            CLINICAL.materialize_subjects(conn)
            self.assertEqual(result["status"], "loaded")
            self.assertEqual(result["rows"], 2)
            self.assertEqual(result["subjects_with_imaging"], 1)
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM agent_clinical_subjects"
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM agent_clinical_all_subjects"
                ).fetchone()[0],
                2,
            )
            subject = conn.execute(
                """SELECT sex_at_birth, has_imaging
                   FROM agent_clinical_subjects WHERE subject_id = 'SUB-1'"""
            ).fetchone()
            self.assertEqual(tuple(subject), ("Female", 1))
            source = conn.execute(
                """SELECT source_priority, source_lineage,
                          length(artifact_sha256)
                   FROM clinical_sources WHERE source_kind = 'idc_clinical'"""
            ).fetchone()
            self.assertEqual(
                tuple(source),
                (300, "tcia-official-clinical:test", 64),
            )
            conn.close()

    def test_precedence_conflicts_and_incremental_reuse(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            official = root / "clinical.csv"
            official.write_text(
                "PatientID,Sex,Vital Status,Overall Survival Days\n"
                "SUB-1,F,Dead,400\n",
                encoding="utf-8",
            )
            snapshot = root / "snapshot.sqlite"
            self._make_snapshot(snapshot, official.as_uri())
            seed = root / "legacy.sqlite"
            self._make_seed(seed)
            first = root / "clinical.sqlite"
            first_gzip = root / "clinical.sqlite.gz"
            first_manifest = root / "clinical_manifest.json"

            self._run(
                "build",
                "--snapshot-db",
                str(snapshot),
                "--legacy-seed-db",
                str(seed),
                "--out",
                str(first),
                "--gzip-out",
                str(first_gzip),
                "--manifest-out",
                str(first_manifest),
                "--no-fetch-idc-clinical",
                "--replace",
            )
            self._run("validate", "--db", str(first))

            conn = sqlite3.connect(first)
            conn.row_factory = sqlite3.Row
            subject = conn.execute(
                """SELECT * FROM agent_clinical_subjects
                   WHERE short_title = 'TEST' AND subject_id = 'SUB-1'"""
            ).fetchone()
            self.assertIsNotNone(subject)
            self.assertEqual(subject["sex_at_birth"], "Female")
            self.assertEqual(subject["vital_status"], "Dead")
            self.assertEqual(subject["overall_survival_days"], "400")
            self.assertGreaterEqual(subject["conflict_count"], 2)
            priorities = dict(
                conn.execute(
                    """SELECT source_kind, MAX(source_priority)
                       FROM clinical_facts GROUP BY source_kind"""
                )
            )
            self.assertEqual(
                priorities,
                {"cda": 200, "dicom": 100, "tcia_clinical_download": 400},
            )
            summary_subjects = conn.execute(
                """SELECT subjects FROM agent_clinical_dataset_summary
                   WHERE short_title = 'TEST'"""
            ).fetchone()[0]
            self.assertEqual(summary_subjects, 1)
            conn.close()

            # Reuse must not need the original artifact when the Collection
            # Manager signature is unchanged.
            official.unlink()
            second = root / "clinical-second.sqlite"
            second_manifest = root / "clinical-second-manifest.json"
            self._run(
                "build",
                "--snapshot-db",
                str(snapshot),
                "--previous-db",
                str(first),
                "--out",
                str(second),
                "--manifest-out",
                str(second_manifest),
                "--no-fetch-idc-clinical",
                "--no-fetch-cda",
                "--replace",
            )
            conn = sqlite3.connect(second)
            status = conn.execute(
                "SELECT ingest_status FROM clinical_downloads"
            ).fetchone()[0]
            count = conn.execute(
                "SELECT COUNT(*) FROM agent_clinical_subjects"
            ).fetchone()[0]
            conn.close()
            self.assertEqual(status, "reused")
            self.assertEqual(count, 1)
            self.assertEqual(
                json.loads(first_manifest.read_text())["release_fingerprint"],
                json.loads(second_manifest.read_text())["release_fingerprint"],
            )

    def _run(self, *arguments: str) -> None:
        try:
            subprocess.run(
                [sys.executable, str(SCRIPT), *arguments],
                check=True,
                text=True,
                capture_output=True,
            )
        except subprocess.CalledProcessError as exc:
            self.fail(
                f"command failed with {exc.returncode}: "
                f"stdout={exc.stdout!r} stderr={exc.stderr!r}"
            )

    @staticmethod
    def _make_snapshot(path: Path, url: str) -> None:
        conn = sqlite3.connect(path)
        conn.execute(
            """CREATE TABLE agent_current_downloads (
                hidden INTEGER,
                short_title TEXT,
                dataset_type TEXT,
                title TEXT,
                download_id TEXT,
                download_title TEXT,
                download_url TEXT,
                date_updated TEXT,
                file_types TEXT,
                download_types TEXT,
                data_types TEXT,
                access_level TEXT,
                controlled_access INTEGER,
                description TEXT
            )"""
        )
        conn.execute(
            """INSERT INTO agent_current_downloads VALUES
               (0, 'TEST', 'Collection', 'Test collection', '1',
                'Clinical data', ?, '2026-01-01', '["CSV"]',
                '["Clinical Data"]', '["Demographic"]', 'open', 0,
                'Official patient clinical spreadsheet')""",
            (url,),
        )
        conn.commit()
        conn.close()

    @staticmethod
    def _make_seed(path: Path) -> None:
        conn = sqlite3.connect(path)
        conn.executescript(
            """
            CREATE TABLE dataset (
                dataset_id TEXT PRIMARY KEY,
                tcia_short_title TEXT NOT NULL
            );
            CREATE TABLE subject (
                subject_id TEXT PRIMARY KEY,
                dataset_id TEXT,
                cda_subject_id TEXT,
                source_subject_value TEXT,
                ethnicity TEXT,
                ncbi_taxonomy_id TEXT,
                race TEXT,
                sex_at_birth TEXT,
                vital_status TEXT,
                cda_row_json TEXT,
                source_json TEXT
            );
            CREATE TABLE diagnosis (
                diagnosis_id TEXT PRIMARY KEY,
                subject_id TEXT,
                age_at_diagnosis TEXT,
                metastasis_anatomic_site TEXT,
                primary_diagnosis TEXT,
                primary_site TEXT,
                cda_row_json TEXT
            );
            CREATE TABLE source_subjects (
                source_subject_id TEXT PRIMARY KEY,
                source_db_id TEXT,
                source_table TEXT,
                source_kind TEXT,
                source_column TEXT,
                source_value TEXT,
                normalized_source_value TEXT,
                short_title TEXT,
                dataset_type TEXT,
                id_kind TEXT,
                evidence_json TEXT
            );
            INSERT INTO dataset VALUES ('TEST', 'TEST');
            INSERT INTO subject VALUES
                ('CDA.SUB-1', 'TEST', 'CDA.SUB-1', 'SUB-1', '', '', '',
                 'M', 'Alive', '{}', '{}');
            INSERT INTO diagnosis VALUES
                ('DX-1', 'CDA.SUB-1', '48', '', 'Example cancer',
                 'Example site', '{}');
            INSERT INTO source_subjects VALUES
                ('DICOM-1', 'IDC', 'idc_index', 'idc_index', 'PatientID',
                 'SUB-1', 'sub-1', 'TEST', 'Collection', 'PatientID',
                 '{"short_title":"TEST","context":{"PatientSex":"O","PatientAge":"050Y"}}');
            """
        )
        conn.commit()
        conn.close()


if __name__ == "__main__":
    unittest.main()
