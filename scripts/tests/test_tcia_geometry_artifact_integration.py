import sqlite3
import shutil
import sys
import tempfile
import unittest
import json
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import tcia_public_non_dicom_metadata as public_metadata


class GeometryArtifactIntegrationTests(unittest.TestCase):
    def test_import_preserves_source_for_identical_evidence_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            public_db = root / "public.sqlite"

            def write_results(path: Path, analyzer_version: str, marker: str) -> None:
                with sqlite3.connect(path) as conn:
                    conn.execute(
                        """
                        CREATE TABLE geometry_assessments (
                          assessment_id INTEGER PRIMARY KEY,
                          short_title TEXT, download_id TEXT, asset_id TEXT,
                          geometry_status TEXT, analyzer TEXT, analyzer_version TEXT,
                          assessed_at_utc TEXT, checks_json TEXT, details_json TEXT,
                          error TEXT, local_relative_path TEXT, file_format TEXT,
                          assessment_scope TEXT, series_instance_uid TEXT,
                          study_instance_uid TEXT, dimension INTEGER,
                          shape_json TEXT, spacing_json TEXT, origin_json TEXT,
                          direction_json TEXT
                        )
                        """
                    )
                    conn.execute(
                        "INSERT INTO geometry_assessments VALUES "
                        "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            1, "Demo", "1", "asset-volume",
                            "checked_grid_geometry", "test", analyzer_version,
                            "2026-01-01T00:00:00Z", "{}", "{}", "",
                            "case.nii.gz", "NIFTI", "file", "", "", 3,
                            "[10,10,10]", "[1,1,1]", "[0,0,0]",
                            "[1,0,0,0,1,0,0,0,1]",
                        ),
                    )
                    conn.execute("CREATE TABLE source_marker (value TEXT)")
                    conn.execute("INSERT INTO source_marker VALUES (?)", (marker,))

            with sqlite3.connect(public_db) as conn:
                conn.executescript(public_metadata.SCHEMA)
                public_metadata.insert_vocab(conn)
                conn.execute(
                    """INSERT INTO public_non_dicom_assets (
                    asset_id,dataset_type,short_title,download_id,
                    participant_link_status,asset_granularity,file_format,
                    media_kind,spatial_dimensionality,temporal_dimensionality,
                    imaging_domain,object_role,representation_provenance_class,
                    source_system,raw_values_json,provenance_json,quality_flag_json
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        "asset-volume", "Collection", "Demo", "1", "unavailable",
                        "file", "NIFTI", "image_volume", "3d", "none",
                        "radiology", "source_image", "submitted_original",
                        "tcia_wordpress", "{}", "{}", "{}",
                    ),
                )

            first = root / "first.sqlite"
            second = root / "second.sqlite"
            changed = root / "changed.sqlite"
            write_results(first, "1", "first")
            write_results(second, "1", "second")
            write_results(changed, "2", "changed")

            public_metadata.import_geometry_database(public_db, first)
            published_db = root / "published.sqlite"
            shutil.copy2(public_db, published_db)
            with sqlite3.connect(public_db) as conn:
                first_source = conn.execute(
                    "SELECT geometry_assessment_source FROM public_non_dicom_assets"
                ).fetchone()[0]
            with sqlite3.connect(public_db) as conn:
                public_metadata.reset_geometry_surface(conn)
            same = public_metadata.import_geometry_database(
                public_db, second, published_db=published_db
            )
            with sqlite3.connect(public_db) as conn:
                second_source = conn.execute(
                    "SELECT geometry_assessment_source FROM public_non_dicom_assets"
                ).fetchone()[0]
            self.assertEqual(second_source, first_source)
            self.assertEqual(
                same["geometry_results"]["unchanged_sources_preserved"], 1
            )

            public_metadata.import_geometry_database(public_db, changed)
            with sqlite3.connect(public_db) as conn:
                changed_source = conn.execute(
                    "SELECT geometry_assessment_source FROM public_non_dicom_assets"
                ).fetchone()[0]
            self.assertNotEqual(changed_source, first_source)

            for path in (first, second):
                with sqlite3.connect(path) as conn:
                    conn.execute("CREATE TABLE geometry_seed_meta (key TEXT, value TEXT)")
                    conn.executemany("INSERT INTO geometry_seed_meta VALUES (?,?)", (
                        ("scope", "public_non_dicom_current_unchanged_jobs"),
                        ("source_seed_sha256", "a" * 64),
                    ))
                public_metadata.import_geometry_database(public_db, path)
                with sqlite3.connect(public_db) as conn:
                    source = conn.execute(
                        "SELECT geometry_assessment_source FROM public_non_dicom_assets"
                    ).fetchone()[0]
                self.assertEqual(source, "geometry_results.sqlite:sha256:" + "a" * 64)

    def test_reset_geometry_surface_clears_evidence_and_resets_all_assets(self):
        with sqlite3.connect(":memory:") as conn:
            conn.row_factory = sqlite3.Row
            conn.executescript(public_metadata.SCHEMA)
            public_metadata.insert_vocab(conn)
            for asset_id, file_format in (("nifti", "NIFTI"), ("csv", "CSV")):
                conn.execute(
                    """INSERT INTO public_non_dicom_assets (
                    asset_id,dataset_type,short_title,download_id,
                    participant_link_status,asset_granularity,file_format,
                    media_kind,spatial_dimensionality,temporal_dimensionality,
                    imaging_domain,object_role,representation_provenance_class,
                    source_system,raw_values_json,provenance_json,quality_flag_json,
                    geometry_status,geometry_assessment_method,geometry_assessment_source,
                    geometry_details_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (asset_id, "Collection", "Demo", "1", "unavailable", "file",
                     file_format, "image_volume", "unknown", "unknown", "radiology",
                     "source_image", "submitted_original", "tcia_aspera", "{}", "{}",
                     "{}", "checked_grid_geometry", "old", "old", "{}"),
                )
            counts = public_metadata.reset_geometry_surface(conn)
            self.assertEqual(counts["asset_statuses_reset"], 2)
            statuses = dict(conn.execute(
                "SELECT asset_id,geometry_status FROM public_non_dicom_assets"
            ))
            self.assertEqual(statuses, {"nifti": "not_checked", "csv": "not_applicable"})

    def test_legacy_public_dicom_assets_and_dependents_are_purged(self):
        with sqlite3.connect(":memory:") as conn:
            conn.executescript(public_metadata.SCHEMA)
            public_metadata.insert_vocab(conn)
            for asset_id, file_format in (
                ("legacy-dicom", "DICOM"),
                ("keep-nifti", "NIFTI"),
            ):
                conn.execute(
                    """
                    INSERT INTO public_non_dicom_assets (
                      asset_id,dataset_type,short_title,download_id,
                      participant_link_status,asset_granularity,file_format,
                      media_kind,spatial_dimensionality,temporal_dimensionality,
                      imaging_domain,object_role,representation_provenance_class,
                      source_system,raw_values_json,provenance_json,quality_flag_json
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        asset_id, "Analysis Result", "Demo", "1", "unavailable",
                        "file", file_format, "image_volume", "3d", "none",
                        "radiology", "source_image", "submitted_original",
                        "tcia_aspera", "{}", "{}", "{}",
                    ),
                )
                conn.execute(
                    "INSERT INTO public_non_dicom_locations "
                    "(location_id,asset_id,managed_system,system_functions_json,"
                    "access_url,access_level,representation_provenance_class,"
                    "provenance_json) VALUES (?,?,?,?,?,?,?,?)",
                    (
                        f"location-{asset_id}", asset_id, "tcia_aspera",
                        '["distribution_endpoint"]', "https://example.invalid",
                        "open", "submitted_original", "{}",
                    ),
                )
            self.assertEqual(public_metadata.delete_public_dicom_assets(conn), 1)
            self.assertEqual(
                conn.execute(
                    "SELECT group_concat(asset_id) FROM public_non_dicom_assets"
                ).fetchone()[0],
                "keep-nifti",
            )
            self.assertEqual(
                conn.execute(
                    "SELECT group_concat(asset_id) FROM public_non_dicom_locations"
                ).fetchone()[0],
                "keep-nifti",
            )

    def test_documented_partial_job_coverage_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            coverage_path = Path(directory) / "job.coverage.json"
            coverage_path.write_text(
                json.dumps(
                    {
                        "job_id": "job-partial",
                        "short_title": "Demo",
                        "download_status": "partial_source_broken",
                        "complete": False,
                        "analyzable": True,
                        "inventory_non_directory_entries": 4391,
                        "downloaded_files": 4390,
                        "file_count_coverage": 4390 / 4391,
                        "missing_paths": ["/Demo/missing.nii.gz"],
                        "source_error": {"http_code": 500},
                    }
                )
            )
            with sqlite3.connect(":memory:") as conn:
                conn.row_factory = sqlite3.Row
                conn.executescript(public_metadata.SCHEMA)
                public_metadata.insert_vocab(conn)
                conn.execute(
                    """
                    INSERT INTO public_non_dicom_assets (
                      asset_id,dataset_type,short_title,download_id,
                      participant_link_status,asset_granularity,file_format,
                      media_kind,spatial_dimensionality,temporal_dimensionality,
                      imaging_domain,object_role,representation_provenance_class,
                      source_system,raw_values_json,provenance_json,quality_flag_json
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        "asset-demo", "Collection", "Demo", "1", "unavailable",
                        "download", "NIFTI", "image_volume", "unknown", "unknown",
                        "radiology", "source_image", "submitted_original",
                        "tcia_aspera", "{}", "{}", "{}",
                    ),
                )
                self.assertEqual(
                    public_metadata.ingest_geometry_coverage(
                        conn, [coverage_path]
                    ),
                    1,
                )
                row = conn.execute(
                    "SELECT * FROM agent_public_non_dicom_geometry_job_coverage"
                ).fetchone()
                self.assertEqual(row["downloaded_files"], 4390)
                self.assertEqual(row["complete"], 0)

    def test_defaults_and_imported_assessment(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result_db = root / "geometry.sqlite"
            with sqlite3.connect(result_db) as conn:
                conn.execute(
                    """
                    CREATE TABLE geometry_assessments (
                      assessment_id INTEGER PRIMARY KEY,
                      short_title TEXT, download_id TEXT,
                      asset_id TEXT, geometry_status TEXT, analyzer TEXT,
                      analyzer_version TEXT, assessed_at_utc TEXT,
                      checks_json TEXT, details_json TEXT, error TEXT,
                      local_relative_path TEXT, file_format TEXT,
                      assessment_scope TEXT, series_instance_uid TEXT,
                      study_instance_uid TEXT, dimension INTEGER,
                      shape_json TEXT, spacing_json TEXT, origin_json TEXT,
                      direction_json TEXT
                    )
                    """
                )
                conn.execute(
                    "INSERT INTO geometry_assessments VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        1,
                        "Demo",
                        "1",
                        "asset-volume",
                        "checked_grid_geometry",
                        "test",
                        "1",
                        "2026-01-01T00:00:00Z",
                        '{"finite_affine":true}',
                        "{}",
                        "",
                        "case.nii.gz",
                        "NIFTI",
                        "file",
                        "",
                        "",
                        3,
                        "[10,10,10]",
                        "[1,1,1]",
                        "[0,0,0]",
                        "[1,0,0,0,1,0,0,0,1]",
                    ),
                )
                conn.execute(
                    "INSERT INTO geometry_assessments VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        2,
                        "Demo",
                        "1",
                        "asset-volume",
                        "checked_invalid_geometry",
                        "test",
                        "1",
                        "2026-01-01T00:01:00Z",
                        '{"finite_affine":false}',
                        "{}",
                        "invalid affine",
                        "case-2.nii.gz",
                        "NIFTI",
                        "file",
                        "",
                        "",
                        3,
                        "[10,10,10]",
                        "[1,1,1]",
                        "[0,0,0]",
                        "[0,0,0,0,0,0,0,0,0]",
                    ),
                )

            with sqlite3.connect(":memory:") as conn:
                conn.row_factory = sqlite3.Row
                conn.executescript(public_metadata.SCHEMA)
                public_metadata.insert_vocab(conn)
                base = {
                    "dataset_type": "Collection",
                    "short_title": "Demo",
                    "download_row_id": 1,
                    "download_id": "1",
                    "subject_id": "CASE-1",
                    "subject_id_namespace": "tcia_dataset:Demo",
                    "participant_link_status": "source_supported",
                    "asset_granularity": "file",
                    "asset_name": "",
                    "package_path": "",
                    "container_format": "",
                    "media_kind": "image_volume",
                    "spatial_dimensionality": "unknown",
                    "temporal_dimensionality": "unknown",
                    "imaging_domain": "radiology",
                    "modality": "MR",
                    "object_role": "source_image",
                    "represented_file_count": 1,
                    "size_bytes": 1,
                    "checksum": "",
                    "checksum_algorithm": "",
                    "representation_provenance_class": "submitted_original",
                    "source_system": "tcia_wordpress",
                    "source_record_id": "",
                    "source_url": "",
                    "raw_values_json": "{}",
                    "provenance_json": "{}",
                    "quality_flag_json": "{}",
                }
                public_metadata.insert_asset(
                    conn,
                    {
                        **base,
                        "asset_id": "asset-volume",
                        "file_name": "case.nii.gz",
                        "file_format": "NIFTI",
                    },
                )
                public_metadata.insert_asset(
                    conn,
                    {
                        **base,
                        "asset_id": "asset-image",
                        "file_name": "case.png",
                        "file_format": "PNG",
                        "media_kind": "still_image",
                    },
                )
                self.assertEqual(public_metadata.initialize_geometry_statuses(conn), 2)
                self.assertEqual(
                    conn.execute(
                        "SELECT geometry_status FROM public_non_dicom_assets "
                        "WHERE asset_id='asset-volume'"
                    ).fetchone()[0],
                    "not_checked",
                )
                self.assertEqual(
                    conn.execute(
                        "SELECT geometry_status FROM public_non_dicom_assets "
                        "WHERE asset_id='asset-image'"
                    ).fetchone()[0],
                    "not_applicable",
                )
                counts = public_metadata.ingest_geometry_results(conn, result_db)
                self.assertEqual(counts["matched_assets"], 1)
                self.assertEqual(counts["matched_rows"], 2)
                self.assertEqual(
                    conn.execute(
                        "SELECT geometry_status FROM public_non_dicom_assets "
                        "WHERE asset_id='asset-volume'"
                    ).fetchone()[0],
                    "mixed",
                )
                self.assertEqual(
                    conn.execute(
                        "SELECT COUNT(*) FROM public_non_dicom_geometry_assessments"
                    ).fetchone()[0],
                    2,
                )

    def test_unique_fallbacks_preserve_rows_without_source_asset_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            result_db = Path(directory) / "geometry.sqlite"
            with sqlite3.connect(result_db) as source:
                source.execute(
                    """
                    CREATE TABLE geometry_assessments (
                      assessment_id INTEGER PRIMARY KEY,
                      short_title TEXT, download_id TEXT, asset_id TEXT,
                      geometry_status TEXT, analyzer TEXT, analyzer_version TEXT,
                      assessed_at_utc TEXT, checks_json TEXT, details_json TEXT,
                      error TEXT, local_relative_path TEXT, file_format TEXT,
                      assessment_scope TEXT, series_instance_uid TEXT,
                      study_instance_uid TEXT, dimension INTEGER,
                      shape_json TEXT, spacing_json TEXT, origin_json TEXT,
                      direction_json TEXT
                    )
                    """
                )
                base = (
                    "", "checked_grid_geometry", "test", "1",
                    "2026-01-01T00:00:00Z", "{}", "{}", "",
                )
                geometry = ("file", "", "", 3, "[]", "[]", "[]", "[]")
                source.execute(
                    "INSERT INTO geometry_assessments VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (1, "Aggregate", "10", *base, "extracted/case.nii.gz", "NIFTI", *geometry),
                )
                source.execute(
                    "INSERT INTO geometry_assessments VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        2, "Series", "20", *base,
                        "wrapper/Series/package/case/T1w", "DICOM",
                        "dicom_series", "1.2.3", "1.2", 3,
                        "[]", "[]", "[]", "[]",
                    ),
                )

            with sqlite3.connect(":memory:") as conn:
                conn.row_factory = sqlite3.Row
                conn.executescript(public_metadata.SCHEMA)
                public_metadata.insert_vocab(conn)
                values = {
                    "download_row_id": None,
                    "subject_id": "",
                    "subject_id_namespace": "",
                    "participant_link_status": "unavailable",
                    "asset_name": "",
                    "container_format": "",
                    "media_kind": "image_volume",
                    "spatial_dimensionality": "unknown",
                    "temporal_dimensionality": "unknown",
                    "imaging_domain": "radiology",
                    "modality": "MR",
                    "object_role": "source_image",
                    "represented_file_count": 1,
                    "size_bytes": 1,
                    "checksum": "",
                    "checksum_algorithm": "",
                    "representation_provenance_class": "submitted_original",
                    "source_system": "tcia_aspera",
                    "source_record_id": "",
                    "source_url": "",
                    "raw_values_json": "{}",
                    "provenance_json": "{}",
                    "quality_flag_json": "{}",
                }
                public_metadata.insert_asset(
                    conn,
                    {
                        **values,
                        "asset_id": "asset-download",
                        "dataset_type": "Collection",
                        "short_title": "Aggregate",
                        "download_id": "10",
                        "asset_granularity": "download",
                        "file_name": "",
                        "package_path": "",
                        "file_format": "NIFTI",
                    },
                )
                public_metadata.insert_asset(
                    conn,
                    {
                        **values,
                        "asset_id": "asset-series",
                        "dataset_type": "Collection",
                        "short_title": "Series",
                        "download_id": "20",
                        "asset_granularity": "participant_modality",
                        "file_name": "",
                        "package_path": "Series/package/case/T1w",
                        "file_format": "DICOM",
                    },
                )
                public_metadata.initialize_geometry_statuses(conn)
                counts = public_metadata.ingest_geometry_results(conn, result_db)
                self.assertEqual(counts["unmatched_rows"], 0)
                self.assertEqual(counts["excluded_dicom_rows"], 1)
                self.assertEqual(counts["download_asset_mapped_rows"], 1)
                self.assertEqual(counts["package_path_mapped_rows"], 0)
                self.assertEqual(counts["matched_rows"], 1)


if __name__ == "__main__":
    unittest.main()
