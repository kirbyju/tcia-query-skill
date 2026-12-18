#!/usr/bin/env python3

from __future__ import annotations

import sqlite3
import argparse
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "tcia_metadata_change_report.py"
SPEC = importlib.util.spec_from_file_location("tcia_metadata_change_report", SCRIPT)
change_report = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = change_report
SPEC.loader.exec_module(change_report)
REGISTRY_SPEC = importlib.util.spec_from_file_location(
    "tcia_correction_registry_for_change_report",
    SCRIPT.parent / "tcia_correction_registry.py",
)
registry = importlib.util.module_from_spec(REGISTRY_SPEC)
assert REGISTRY_SPEC.loader is not None
sys.modules[REGISTRY_SPEC.name] = registry
REGISTRY_SPEC.loader.exec_module(registry)


class MetadataChangeReportTest(unittest.TestCase):
    def test_json_serialization_order_is_nonsemantic_but_content_is_not(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            old = Path(directory) / "old.sqlite"
            new = Path(directory) / "new.sqlite"
            for path, raw in (
                (old, '{"a":1,"nested":{"x":2,"y":3}}'),
                (new, '{"nested":{"y":3,"x":2},"a":1}'),
            ):
                with sqlite3.connect(path) as conn:
                    conn.execute(
                        "CREATE TABLE agent_datasets (dataset_type TEXT, "
                        "short_title TEXT, raw_json TEXT, "
                        "PRIMARY KEY (dataset_type,short_title))"
                    )
                    conn.execute(
                        "INSERT INTO agent_datasets VALUES ('Collection','DEMO',?)",
                        (raw,),
                    )
            spec = change_report.PROFILES["snapshot"][0]
            with sqlite3.connect(new) as new_conn, sqlite3.connect(old) as old_conn:
                result = change_report.compare_keyed_rows(
                    new_conn, old_conn, spec, max_items=10
                )
            self.assertEqual(result[:3], (0, 0, 0))
            with sqlite3.connect(new) as conn:
                conn.execute(
                    "UPDATE agent_datasets SET raw_json=?",
                    ('{"a":1,"nested":{"x":2,"y":4}}',),
                )
            with sqlite3.connect(new) as new_conn, sqlite3.connect(old) as old_conn:
                result = change_report.compare_keyed_rows(
                    new_conn, old_conn, spec, max_items=10
                )
            self.assertEqual(result[:3], (0, 0, 1))

    def test_report_records_exact_baseline_fingerprint(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot = root / "snapshot.sqlite"
            report = root / "report.json"
            markdown = root / "report.md"
            with sqlite3.connect(snapshot) as conn:
                conn.execute(
                    "CREATE TABLE agent_datasets (dataset_type TEXT, "
                    "short_title TEXT, raw_json TEXT, "
                    "PRIMARY KEY (dataset_type,short_title))"
                )
            fingerprint = "f" * 64
            result = subprocess.run(
                [
                    sys.executable, str(SCRIPT), "--snapshot-new", str(snapshot),
                    "--baseline-fingerprint", fingerprint,
                    "--json-out", str(report), "--markdown-out", str(markdown),
                ],
                text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(
                json.loads(report.read_text())["baseline_release_fingerprint"],
                fingerprint,
            )
            self.assertIn(f"Baseline release fingerprint: `{fingerprint}`", markdown.read_text())

    def test_datacite_event_metrics_are_preserved_but_nonsemantic_for_release_review(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            old = Path(directory) / "old.sqlite"
            new = Path(directory) / "new.sqlite"
            for path, count in ((old, 1), (new, 9)):
                with sqlite3.connect(path) as conn:
                    conn.execute(
                        """CREATE TABLE agent_datacite_dois (
                           doi TEXT PRIMARY KEY, title TEXT, citation_count INTEGER,
                           view_count INTEGER, download_count INTEGER, reference_count INTEGER,
                           normalized_json TEXT, raw_json TEXT)"""
                    )
                    conn.execute(
                        "INSERT INTO agent_datacite_dois VALUES (?,?,?,?,?,?,?,?)",
                        (
                            "10.7937/test", "Dataset", count, count, count, count,
                            json.dumps({"title": "Dataset", "citation_count": count}),
                            json.dumps({"attributes": {"citationCount": count}}),
                        ),
                    )
            spec = change_report.PROFILES["snapshot"][2]
            with sqlite3.connect(new) as new_conn, sqlite3.connect(old) as old_conn:
                added, removed, modified, *_ = change_report.compare_keyed_rows(
                    new_conn, old_conn, spec, max_items=10
                )
            self.assertEqual((added, removed, modified), (0, 0, 0))
            with sqlite3.connect(new) as conn:
                conn.execute(
                    "UPDATE agent_datacite_dois SET normalized_json=?",
                    (json.dumps({"title": "Renamed", "citation_count": 9}),),
                )
            with sqlite3.connect(new) as new_conn, sqlite3.connect(old) as old_conn:
                added, removed, modified, *_ = change_report.compare_keyed_rows(
                    new_conn, old_conn, spec, max_items=10
                )
            self.assertEqual((added, removed, modified), (0, 0, 1))

    def test_public_download_row_ordinal_is_nonsemantic(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / "old.sqlite"
            new = root / "new.sqlite"
            for path, row_id in ((old, 10), (new, 15)):
                with sqlite3.connect(path) as conn:
                    conn.execute(
                        "CREATE TABLE public_non_dicom_assets ("
                        "asset_id TEXT PRIMARY KEY, download_row_id INTEGER, "
                        "source_url TEXT)"
                    )
                    conn.execute(
                        "INSERT INTO public_non_dicom_assets VALUES ('a', ?, 'same')",
                        (row_id,),
                    )
            spec = change_report.PROFILES["public"][0]
            with sqlite3.connect(new) as new_conn, sqlite3.connect(old) as old_conn:
                added, removed, modified, *_ = change_report.compare_keyed_rows(
                    new_conn, old_conn, spec, max_items=10
                )
            self.assertEqual((added, removed, modified), (0, 0, 0))
            with sqlite3.connect(new) as conn:
                conn.execute(
                    "UPDATE public_non_dicom_assets SET source_url='changed'"
                )
            with sqlite3.connect(new) as new_conn, sqlite3.connect(old) as old_conn:
                added, removed, modified, *_ = change_report.compare_keyed_rows(
                    new_conn, old_conn, spec, max_items=10
                )
            self.assertEqual((added, removed, modified), (0, 0, 1))

    def test_download_row_ordinals_are_nonsemantic_but_routing_fields_are_not(self) -> None:
        cases = (
            (
                "snapshot",
                change_report.PROFILES["snapshot"][1],
                "dataset_type TEXT, short_title TEXT, download_id TEXT",
                ("Collection", "DEMO", "123"),
            ),
            (
                "controlled",
                change_report.PROFILES["controlled"][0],
                "short_title TEXT, download_id TEXT, route_system TEXT",
                ("DEMO", "123", "General Commons"),
            ),
        )
        for label, spec, identity_columns, identity_values in cases:
            with (
                self.subTest(profile=label),
                tempfile.TemporaryDirectory() as directory,
            ):
                old = Path(directory) / "old.sqlite"
                new = Path(directory) / "new.sqlite"
                columns = (
                    f"{identity_columns}, download_row_id INTEGER, "
                    "source_url TEXT, license_status TEXT, access_level TEXT"
                )
                placeholders = ",".join("?" for _ in range(len(identity_values) + 4))
                for path, row_id in ((old, 10), (new, 15)):
                    with sqlite3.connect(path) as conn:
                        conn.execute(f"CREATE TABLE {spec.name} ({columns})")
                        conn.execute(
                            f"INSERT INTO {spec.name} VALUES ({placeholders})",
                            (
                                *identity_values,
                                row_id,
                                "https://example.test/data",
                                "CC BY 4.0",
                                "open",
                            ),
                        )
                with (
                    sqlite3.connect(new) as new_conn,
                    sqlite3.connect(old) as old_conn,
                ):
                    result = change_report.compare_keyed_rows(
                        new_conn, old_conn, spec, max_items=10
                    )
                self.assertEqual(result[:3], (0, 0, 0))

                for column in ("source_url", "license_status", "access_level"):
                    with self.subTest(profile=label, semantic_column=column):
                        with sqlite3.connect(new) as conn:
                            conn.execute(
                                f"UPDATE {spec.name} SET {column}='changed'"
                            )
                        with (
                            sqlite3.connect(new) as new_conn,
                            sqlite3.connect(old) as old_conn,
                        ):
                            result = change_report.compare_keyed_rows(
                                new_conn, old_conn, spec, max_items=10
                            )
                        self.assertEqual(result[:3], (0, 0, 1))
                        with sqlite3.connect(new) as conn:
                            original = {
                                "source_url": "https://example.test/data",
                                "license_status": "CC BY 4.0",
                                "access_level": "open",
                            }[column]
                            conn.execute(
                                f"UPDATE {spec.name} SET {column}=?", (original,)
                            )

    def test_safe_geometry_invalidation_requires_exact_changed_scope(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / "old.sqlite"
            new = root / "new.sqlite"
            report = root / "geometry-refresh.json"
            columns = (
                "asset_id TEXT PRIMARY KEY,dataset_type TEXT,short_title TEXT,"
                "download_id TEXT,source_url TEXT,geometry_status TEXT,"
                "geometry_assessment_method TEXT,geometry_assessment_source TEXT,"
                "geometry_assessed_at_utc TEXT,geometry_details_json TEXT"
            )
            with sqlite3.connect(old) as conn:
                conn.execute(f"CREATE TABLE public_non_dicom_assets ({columns})")
                conn.execute(
                    "INSERT INTO public_non_dicom_assets VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        "asset-a", "Collection", "Demo", '["1"]', "same",
                        "checked_grid_geometry", "test@1", "seed:old",
                        "2026-01-01T00:00:00Z",
                        '{"assessment_count":1,"geometry_statuses":["checked_grid_geometry"]}',
                    ),
                )
            with sqlite3.connect(new) as conn:
                conn.execute(f"CREATE TABLE public_non_dicom_assets ({columns})")
                conn.execute(
                    "INSERT INTO public_non_dicom_assets VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        "asset-a", "Collection", "Demo", '["1"]', "same",
                        "not_checked", "not_assessed", "", None, "{}",
                    ),
                )
            report.write_text(json.dumps({
                "records": [{
                    "status": "changed", "dataset_type": "Collection",
                    "short_title": "Demo", "download_id": "1",
                }]
            }))
            output = root / "report.json"
            command = [
                sys.executable, str(SCRIPT), "--public-new", str(new),
                "--public-old", str(old), "--geometry-refresh-report", str(report),
                "--json-out", str(output), "--fail-on-unexplained-high",
            ]
            accepted = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
            payload = json.loads(output.read_text())
            self.assertEqual(len(payload["accepted_geometry_refreshes"]), 1)
            self.assertFalse(payload["unexplained_high_severity"])

            report.write_text(json.dumps({
                "records": [{
                    "status": "changed", "dataset_type": "Collection",
                    "short_title": "Other", "download_id": "1",
                }]
            }))
            wrong_scope = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(wrong_scope.returncode, 2)

            with sqlite3.connect(new) as conn:
                conn.execute(
                    "UPDATE public_non_dicom_assets SET source_url='also-changed'"
                )
            report.write_text(json.dumps({
                "records": [{
                    "status": "changed", "dataset_type": "Collection",
                    "short_title": "Demo", "download_id": "1",
                }]
            }))
            mixed_change = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(mixed_change.returncode, 2)

    def test_participant_geometry_invalidation_follows_changed_public_scope(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            public_old = root / "public-old.sqlite"
            public_new = root / "public-new.sqlite"
            participant_old = root / "participant-old.sqlite"
            participant_new = root / "participant-new.sqlite"
            report = root / "geometry-refresh.json"
            for path in (public_old, public_new):
                with sqlite3.connect(path) as conn:
                    conn.execute(
                        "CREATE TABLE public_non_dicom_assets (asset_id TEXT PRIMARY KEY,"
                        "dataset_type TEXT,short_title TEXT,download_id TEXT)"
                    )
            participant_columns = (
                "participant_asset_id TEXT PRIMARY KEY,participant_key TEXT,"
                "geometry_status TEXT,geometry_checked_count INTEGER,"
                "geometry_regular_count INTEGER,geometry_not_regular_count INTEGER,"
                "geometry_not_checked_count INTEGER"
            )
            for path, values in (
                (participant_old, ("checked_grid_geometry", 3, 3, 0, 0)),
                (participant_new, ("not_checked", 0, 0, 0, 3)),
            ):
                with sqlite3.connect(path) as conn:
                    conn.execute(
                        "CREATE TABLE participants (participant_key TEXT PRIMARY KEY,"
                        "dataset_type TEXT,short_title TEXT)"
                    )
                    conn.execute(f"CREATE TABLE participant_assets ({participant_columns})")
                    conn.execute("INSERT INTO participants VALUES ('p1','Collection','Demo')")
                    conn.execute(
                        "INSERT INTO participant_assets VALUES (?,?,?,?,?,?,?)",
                        ("pa1", "p1", *values),
                    )
            report.write_text(json.dumps({"records": [{
                "status": "changed", "dataset_type": "Collection",
                "short_title": "Demo", "download_id": "1",
            }]}))
            high_change = {
                "artifact": "participant_inventory",
                "table": "participant_assets",
                "change_kind": "modified",
                "primary_key": [["participant_asset_id", "pa1"]],
            }
            accepted = change_report.accepted_geometry_refreshes(
                [high_change],
                [
                    ("public", public_new, public_old),
                    ("participant", participant_new, participant_old),
                ],
                report,
            )
            self.assertEqual(len(accepted), 1)
            self.assertEqual(accepted[0]["scope"], ["Collection", "Demo", "*"])

    def test_verified_geometry_promotion_follows_unchanged_scope(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / "old.sqlite"
            new = root / "new.sqlite"
            report = root / "geometry-refresh.json"
            columns = (
                "asset_id TEXT PRIMARY KEY,dataset_type TEXT,short_title TEXT,"
                "download_id TEXT,source_url TEXT,geometry_status TEXT,"
                "geometry_assessment_method TEXT,geometry_assessment_source TEXT,"
                "geometry_assessed_at_utc TEXT,geometry_details_json TEXT"
            )
            with sqlite3.connect(old) as conn:
                conn.execute(f"CREATE TABLE public_non_dicom_assets ({columns})")
                conn.execute(
                    "INSERT INTO public_non_dicom_assets VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        "asset-a", "Collection", "Demo", '["1"]', "same",
                        "not_checked", "not_assessed", "", None, "{}",
                    ),
                )
            with sqlite3.connect(new) as conn:
                conn.execute(f"CREATE TABLE public_non_dicom_assets ({columns})")
                conn.execute(
                    "INSERT INTO public_non_dicom_assets VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        "asset-a", "Collection", "Demo", '["1"]', "same",
                        "checked_grid_geometry", "tcia_geometry_batch@1",
                        "geometry_seed:job-a", "2026-10-07T00:00:00Z",
                        "{}",
                    ),
                )
            report.write_text(json.dumps({"records": [{
                "status": "unchanged", "dataset_type": "Collection",
                "short_title": "Demo", "download_id": "1",
            }]}))
            output = root / "report.json"
            command = [
                sys.executable, str(SCRIPT), "--public-new", str(new),
                "--public-old", str(old), "--geometry-refresh-report", str(report),
                "--json-out", str(output), "--fail-on-unexplained-high",
            ]
            accepted = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
            payload = json.loads(output.read_text())
            self.assertEqual(len(payload["accepted_geometry_refreshes"]), 1)
            self.assertFalse(payload["unexplained_high_severity"])

            report.write_text(json.dumps({"records": [{
                "status": "changed", "dataset_type": "Collection",
                "short_title": "Demo", "download_id": "1",
            }]}))
            wrong_scope_status = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(wrong_scope_status.returncode, 2)

            with sqlite3.connect(new) as conn:
                conn.execute(
                    "UPDATE public_non_dicom_assets SET source_url='also-changed'"
                )
            report.write_text(json.dumps({"records": [{
                "status": "unchanged", "dataset_type": "Collection",
                "short_title": "Demo", "download_id": "1",
            }]}))
            mixed_change = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(mixed_change.returncode, 2)

    def test_participant_geometry_promotion_follows_unchanged_public_scope(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            public_old = root / "public-old.sqlite"
            public_new = root / "public-new.sqlite"
            participant_old = root / "participant-old.sqlite"
            participant_new = root / "participant-new.sqlite"
            report = root / "geometry-refresh.json"
            for path in (public_old, public_new):
                with sqlite3.connect(path) as conn:
                    conn.execute(
                        "CREATE TABLE public_non_dicom_assets (asset_id TEXT PRIMARY KEY,"
                        "dataset_type TEXT,short_title TEXT,download_id TEXT)"
                    )
            participant_columns = (
                "participant_asset_id TEXT PRIMARY KEY,participant_key TEXT,"
                "geometry_status TEXT,geometry_checked_count INTEGER,"
                "geometry_regular_count INTEGER,geometry_not_regular_count INTEGER,"
                "geometry_not_checked_count INTEGER"
            )
            for path, values in (
                (participant_old, ("not_checked", 0, 0, 0, 3)),
                (participant_new, ("checked_grid_geometry", 3, 3, 0, 0)),
            ):
                with sqlite3.connect(path) as conn:
                    conn.execute(
                        "CREATE TABLE participants (participant_key TEXT PRIMARY KEY,"
                        "dataset_type TEXT,short_title TEXT)"
                    )
                    conn.execute(f"CREATE TABLE participant_assets ({participant_columns})")
                    conn.execute("INSERT INTO participants VALUES ('p1','Collection','Demo')")
                    conn.execute(
                        "INSERT INTO participant_assets VALUES (?,?,?,?,?,?,?)",
                        ("pa1", "p1", *values),
                    )
            report.write_text(json.dumps({"records": [{
                "status": "unchanged", "dataset_type": "Collection",
                "short_title": "Demo", "download_id": "1",
            }]}))
            high_change = {
                "artifact": "participant_inventory",
                "table": "participant_assets",
                "change_kind": "modified",
                "primary_key": [["participant_asset_id", "pa1"]],
            }
            accepted = change_report.accepted_geometry_refreshes(
                [high_change],
                [
                    ("public", public_new, public_old),
                    ("participant", participant_new, participant_old),
                ],
                report,
            )
            self.assertEqual(len(accepted), 1)
            self.assertEqual(accepted[0]["scope"], ["Collection", "Demo", "*"])

    def test_high_severity_key_must_equal_ordered_sqlite_primary_key(self) -> None:
        with sqlite3.connect(":memory:") as conn:
            conn.execute(
                "CREATE TABLE keyed (a TEXT,b TEXT,value TEXT,PRIMARY KEY (a,b))"
            )
            change_report.validate_declared_key(
                conn, change_report.TableSpec("keyed", ("a", "b"), "high")
            )
            with self.assertRaisesRegex(RuntimeError, "differs from SQLite primary key"):
                change_report.validate_declared_key(
                    conn, change_report.TableSpec("keyed", ("a",), "high")
                )
            with self.assertRaisesRegex(RuntimeError, "differs from SQLite primary key"):
                change_report.validate_declared_key(
                    conn, change_report.TableSpec("keyed", ("b", "a"), "high")
                )

    def test_independent_registry_build_times_are_nonsemantic_but_validation_results_are_semantic(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / "old.sqlite"
            new = root / "new.sqlite"
            report = root / "same.json"
            registry.build_registry(old, observed_at="2026-09-11T00:00:00Z")
            registry.build_registry(new, observed_at="2026-09-12T00:00:00Z")

            same = subprocess.run(
                [
                    sys.executable, str(SCRIPT),
                    "--correction-new", str(new),
                    "--correction-old", str(old),
                    "--json-out", str(report),
                    "--fail-on-unexplained-high",
                ],
                text=True, capture_output=True,
            )
            self.assertEqual(same.returncode, 0, same.stdout + same.stderr)
            baseline = json.loads(report.read_text())
            correction_rows = [
                row for row in baseline["comparisons"] if row["asset"] == "correction"
            ]
            self.assertTrue(correction_rows)
            self.assertTrue(all(
                row["added"] == row["removed"] == row["modified"] == 0
                for row in correction_rows
            ))
            baseline_digest = baseline["report_sha256"]
            repeated_report = root / "same-repeated.json"
            repeated = subprocess.run(
                [
                    sys.executable, str(SCRIPT),
                    "--correction-new", str(new),
                    "--correction-old", str(old),
                    "--json-out", str(repeated_report),
                    "--fail-on-unexplained-high",
                ],
                text=True, capture_output=True,
            )
            self.assertEqual(repeated.returncode, 0, repeated.stdout + repeated.stderr)
            self.assertEqual(
                json.loads(repeated_report.read_text())["report_sha256"],
                baseline_digest,
            )

            timestamp_only = root / "changed-case-timestamps.sqlite"
            timestamp_report = root / "changed-case-timestamps.json"
            shutil.copyfile(new, timestamp_only)
            with sqlite3.connect(timestamp_only) as conn:
                conn.execute(
                    "UPDATE correction_cases SET first_observed_at=?, last_observed_at=?",
                    ("2026-09-13T00:00:00Z", "2026-09-14T00:00:00Z"),
                )
                conn.commit()
            timestamp_result = subprocess.run(
                [
                    sys.executable, str(SCRIPT),
                    "--correction-new", str(timestamp_only),
                    "--correction-old", str(new),
                    "--json-out", str(timestamp_report),
                    "--fail-on-unexplained-high",
                ],
                text=True, capture_output=True,
            )
            self.assertEqual(
                timestamp_result.returncode,
                0,
                timestamp_result.stdout + timestamp_result.stderr,
            )
            timestamp_payload = json.loads(timestamp_report.read_text())
            case_comparison = next(
                row for row in timestamp_payload["comparisons"]
                if row["asset"] == "correction"
                and row["table"] == "correction_cases"
            )
            self.assertEqual(case_comparison["modified"], 0)

            for column, value in (("status", "failed"), ("evidence_sha256", "f" * 64)):
                with self.subTest(column=column):
                    changed = root / f"changed-{column}.sqlite"
                    changed_report = root / f"changed-{column}.json"
                    shutil.copyfile(new, changed)
                    with sqlite3.connect(changed) as conn:
                        conn.execute(
                            f"UPDATE correction_validations SET {column}=?",
                            (value,),
                        )
                        conn.commit()
                    result = subprocess.run(
                        [
                            sys.executable, str(SCRIPT),
                            "--correction-new", str(changed),
                            "--correction-old", str(old),
                            "--json-out", str(changed_report),
                            "--fail-on-unexplained-high",
                        ],
                        text=True, capture_output=True,
                    )
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    payload = json.loads(changed_report.read_text())
                    self.assertNotEqual(payload["report_sha256"], baseline_digest)
                    validation = next(
                        row for row in payload["comparisons"]
                        if row["asset"] == "correction"
                        and row["table"] == "correction_validations"
                    )
                    self.assertEqual(validation["modified"], 1)
                    self.assertTrue(any(
                        item.startswith("correction_registry.correction_validations:")
                        for item in payload["unexplained_high_severity"]
                    ))

    def test_registry_refresh_times_and_health_details_are_nonsemantic(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot = root / "snapshot.sqlite"
            registry_path = root / "registry.sqlite"
            prior = root / "prior.sqlite"
            report = root / "report.json"
            self._snapshot(snapshot, include_new=False)
            with sqlite3.connect(snapshot) as conn:
                conn.execute(
                    "UPDATE agent_datasets SET title='Old Dataset with 10 patients'"
                )
                conn.commit()

            registry.build_registry(
                registry_path,
                snapshot=snapshot,
                observed_at="2026-09-15T00:00:00Z",
            )
            shutil.copy2(registry_path, prior)
            registry.build_registry(
                registry_path,
                snapshot=snapshot,
                observed_at="2026-09-16T00:00:00Z",
                replace=True,
            )

            with sqlite3.connect(prior) as old, sqlite3.connect(registry_path) as new:
                old_time = old.execute(
                    "SELECT last_observed_at FROM correction_cases "
                    "WHERE current_revision_id IS NULL AND short_title='OLD'"
                ).fetchone()[0]
                new_time = new.execute(
                    "SELECT last_observed_at FROM correction_cases "
                    "WHERE current_revision_id IS NULL AND short_title='OLD'"
                ).fetchone()[0]
                self.assertNotEqual(old_time, new_time)
                new.execute(
                    "UPDATE registry_meta SET value=? WHERE key='source_health_json'",
                    (json.dumps({
                        "status": "unverified",
                        "generated_at_utc": "2026-09-16T00:00:00Z",
                        "manifest_sha256": "new-manifest",
                    }),),
                )
                new.commit()

            result = subprocess.run(
                [
                    sys.executable, str(SCRIPT),
                    "--correction-new", str(registry_path),
                    "--correction-old", str(prior),
                    "--json-out", str(report),
                    "--fail-on-unexplained-high",
                ],
                text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            payload = json.loads(report.read_text())
            correction_rows = [
                row for row in payload["comparisons"]
                if row["asset"] == "correction"
            ]
            self.assertTrue(correction_rows)
            self.assertTrue(all(
                row["added"] == row["removed"] == row["modified"] == 0
                for row in correction_rows
            ))
            self.assertFalse(payload["unexplained_high_severity"])

    def test_report_digest_is_semantic_across_repeated_runs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "correction.sqlite"
            self._correction_meta(path, "2026-09-10T00:00:00Z", "verified_current")
            values = {f"{name}_{side}": None for name in change_report.PROFILES for side in ("new", "old")}
            values.update(correction_new=str(path), correction_old=str(path), max_items=20)
            first_args = argparse.Namespace(**values, generated_at_utc="2026-09-11T00:00:00+00:00")
            second_args = argparse.Namespace(**values, generated_at_utc="2026-09-12T00:00:00+00:00")
            first = change_report.build_report(first_args)[2]
            second = change_report.build_report(second_args)[2]
            self.assertNotEqual(first["generated_at_utc"], second["generated_at_utc"])
            self.assertEqual(first["report_sha256"], second["report_sha256"])

    def test_correction_baseline_requires_exact_bootstrap_disposition(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = root / "correction.sqlite"
            report = root / "report.json"
            self._correction_meta(db, "2026-09-11T00:00:00Z", "verified_current")
            evidence = {
                "prior_published_bundle": {
                    "schema_version": 2,
                    "correction_component_absent": True,
                    "release_fingerprint": "a" * 64,
                    "manifest_sha256": "b" * 64,
                },
                "initial_registry": {
                    "decision_set_sha256": "same",
                    "source_health": "verified_current",
                },
                "authorization_scope": {
                    "allows_initial_registry_baseline": True,
                    "allows_metadata_row_changes": False,
                    "allows_future_missing_or_corrupt_registry": False,
                },
                "baseline_mode": {
                    "reason": "component_absent_in_verified_prior_contract",
                    "gating_disposition": "baseline_established_not_compared",
                },
            }
            evidence_json = json.dumps(evidence, sort_keys=True, separators=(",", ":"))
            import hashlib
            evidence_sha = hashlib.sha256(evidence_json.encode()).hexdigest()
            with sqlite3.connect(db) as conn:
                conn.executemany("INSERT INTO registry_meta VALUES (?,?)", [
                    ("bootstrap_evidence_json", evidence_json),
                    ("bootstrap_evidence_sha256", evidence_sha),
                    ("bootstrap_prior_release_fingerprint", "a" * 64),
                ])
                conn.execute(
                    """CREATE TABLE correction_validations (
                       validation_id TEXT PRIMARY KEY,rule_id TEXT,status TEXT,
                       evidence_sha256 TEXT,executed_at TEXT)"""
                )
                conn.execute(
                    "CREATE TABLE correction_releases (release_fingerprint TEXT PRIMARY KEY)"
                )
                conn.execute(
                    """CREATE TABLE correction_release_revisions (
                       release_fingerprint TEXT,revision_id TEXT,
                       PRIMARY KEY (release_fingerprint,revision_id))"""
                )
                conn.execute(
                    """CREATE TABLE correction_effects (
                       effect_id TEXT PRIMARY KEY,revision_id TEXT,artifact TEXT,
                       entity_table TEXT,entity_id TEXT,field_name TEXT,
                       effect_kind TEXT,before_sha256 TEXT,after_sha256 TEXT,
                       before_value_json TEXT,after_value_json TEXT,
                       effect_status TEXT,build_fingerprint TEXT)"""
                )
                conn.execute(
                    """CREATE TABLE correction_decisions (
                       revision_id TEXT PRIMARY KEY,source_kind TEXT)"""
                )
                conn.execute(
                    "INSERT INTO correction_validations VALUES ('v','initial_registry_bootstrap','passed',?,'now')",
                    (evidence_sha,),
                )
                conn.commit()
            accepted = subprocess.run(
                [sys.executable, str(SCRIPT), "--correction-new", str(db),
                 "--json-out", str(report), "--fail-on-unexplained-high"],
                text=True, capture_output=True,
            )
            self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
            baseline = json.loads(report.read_text())["baseline_modes"]
            self.assertEqual(baseline[0]["gating_disposition"], "baseline_established_not_compared")
            self.assertEqual(baseline[0]["prior_release_fingerprint"], "a" * 64)
            self.assertEqual(baseline[0]["evidence_sha256"], evidence_sha)
            old_public = root / "old-public.sqlite"
            new_public = root / "new-public.sqlite"
            self._public(old_public, [("old", "A", "same")])
            self._public(new_public, [("new", "A", "same")])
            unrelated = subprocess.run(
                [
                    sys.executable, str(SCRIPT), "--correction-new", str(db),
                    "--public-old", str(old_public), "--public-new", str(new_public),
                    "--json-out", str(report), "--fail-on-unexplained-high",
                ],
                text=True, capture_output=True,
            )
            self.assertEqual(unrelated.returncode, 2)
            self.assertEqual(len(json.loads(report.read_text())["baseline_modes"]), 1)
            self.assertIn("public_non_dicom.public_non_dicom_assets", unrelated.stdout)
            prior_state_cases = (
                (
                    "release-link",
                    "INSERT INTO correction_releases VALUES ('released')",
                    "DELETE FROM correction_releases",
                ),
                (
                    "release-member",
                    "INSERT INTO correction_release_revisions VALUES ('released','revision')",
                    "DELETE FROM correction_release_revisions",
                ),
                (
                    "consumed-effect",
                    """INSERT INTO correction_effects VALUES
                       ('effect','revision','clinical','clinical_facts','id','',
                        'removed','before','','{}','null','consumed','report')""",
                    "DELETE FROM correction_effects",
                ),
            )
            for label, insert_sql, delete_sql in prior_state_cases:
                with self.subTest(prior_state=label):
                    with sqlite3.connect(db) as conn:
                        conn.execute(insert_sql)
                        conn.commit()
                    reused = subprocess.run(
                        [sys.executable, str(SCRIPT), "--correction-new", str(db),
                         "--fail-on-unexplained-high"],
                        text=True, capture_output=True,
                    )
                    self.assertEqual(reused.returncode, 1)
                    self.assertIn("cannot authorize a missing prior registry", reused.stdout)
                    with sqlite3.connect(db) as conn:
                        conn.execute(delete_sql)
                        conn.commit()
            with sqlite3.connect(db) as conn:
                conn.execute("DELETE FROM registry_meta WHERE key='bootstrap_evidence_sha256'")
                conn.commit()
            rejected = subprocess.run(
                [sys.executable, str(SCRIPT), "--correction-new", str(db),
                 "--fail-on-unexplained-high"], text=True, capture_output=True,
            )
            self.assertEqual(rejected.returncode, 1)
            self.assertIn("hash-valid bootstrap evidence", rejected.stdout)

    def test_reports_new_dataset_and_screening_review(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old_snapshot = root / "old-snapshot.sqlite"
            new_snapshot = root / "new-snapshot.sqlite"
            old_clinical = root / "old-clinical.sqlite"
            new_clinical = root / "new-clinical.sqlite"
            report = root / "report.md"
            self._snapshot(old_snapshot, include_new=False)
            self._snapshot(new_snapshot, include_new=True)
            self._clinical(old_clinical, include_review=False)
            self._clinical(new_clinical, include_review=True)

            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--snapshot-new",
                    str(new_snapshot),
                    "--snapshot-old",
                    str(old_snapshot),
                    "--clinical-new",
                    str(new_clinical),
                    "--clinical-old",
                    str(old_clinical),
                    "--markdown-out",
                    str(report),
                    "--github-actions",
                ],
                check=True,
                text=True,
                capture_output=True,
            )

            markdown = report.read_text()
            self.assertIn("Collection / NEW", markdown)
            self.assertIn("Clinical screening review queue", markdown)
            self.assertIn("`SCREEN`", markdown)
            self.assertIn("Breast Cancer", markdown)
            self.assertIn("Inferred rows applied", markdown)
            self.assertIn("Subjects suppressed", markdown)
            self.assertIn("Curated clinical screening resolutions", markdown)
            self.assertIn("`ACRIN-6698`", markdown)
            self.assertIn(
                "::warning title=TCIA metadata review::"
                "snapshot: agent_datasets added 1 row",
                result.stdout,
            )
            self.assertIn(
                "clinical screening review required: SCREEN",
                result.stdout,
            )
            self.assertIn(
                "clinical screening review resolved: ACRIN-6698",
                result.stdout,
            )

    def test_streaming_digest_detects_equal_count_substitution_and_modification(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old_public = root / "old-public.sqlite"
            new_public = root / "new-public.sqlite"
            report_json = root / "report.json"
            self._public(old_public, [("a", "A", "raw-a"), ("b", "B", "raw-b")])
            self._public(new_public, [("a", "A2", "raw-a"), ("c", "C", "raw-c")])
            result = subprocess.run(
                [
                    sys.executable, str(SCRIPT),
                    "--public-new", str(new_public),
                    "--public-old", str(old_public),
                    "--json-out", str(report_json),
                    "--fail-on-unexplained-high",
                ],
                text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 2)
            payload = json.loads(report_json.read_text())
            assets = next(
                row for row in payload["comparisons"]
                if row["table"] == "public_non_dicom_assets"
            )
            self.assertEqual(assets["new"], assets["old"])
            self.assertEqual(
                (assets["added"], assets["removed"], assets["modified"]),
                (1, 1, 1),
            )
            self.assertEqual(len(payload["report_sha256"]), 64)
            self.assertTrue(payload["unexplained_high_severity"])

    def test_same_content_pk_substitution_reports_one_to_one_migration_but_stays_gated(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / "old.sqlite"
            new = root / "new.sqlite"
            report = root / "report.json"
            for path, fact_id in ((old, "legacy-id"), (new, "canonical-id")):
                with sqlite3.connect(path) as conn:
                    conn.execute(
                        "CREATE TABLE clinical_facts (fact_id TEXT PRIMARY KEY,payload TEXT)"
                    )
                    conn.execute(
                        "INSERT INTO clinical_facts VALUES (?, 'unchanged')", (fact_id,)
                    )
            result = subprocess.run(
                [
                    sys.executable, str(SCRIPT), "--clinical-new", str(new),
                    "--clinical-old", str(old), "--json-out", str(report),
                    "--fail-on-unexplained-high",
                ],
                text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 2)
            payload = json.loads(report.read_text())
            self.assertEqual(len(payload["primary_key_migrations"]), 1)
            migration = payload["primary_key_migrations"][0]
            self.assertEqual(migration["old_primary_key"], [["fact_id", "legacy-id"]])
            self.assertEqual(migration["new_primary_key"], [["fact_id", "canonical-id"]])
            self.assertEqual(len(payload["semantic_changes"]), 2)
            self.assertEqual(len(payload["unexplained_high_severity"]), 2)

    def test_cda_fact_identity_migration_is_reported_without_delete_add_noise(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / "old.sqlite"
            new = root / "new.sqlite"
            report = root / "report.json"
            for path, fact_id, source_row_id, provenance in (
                (old, "legacy-id", "legacy-row", '{"row_number":17}'),
                (new, "stable-id", "stable-row", '{"row_identity":"row-key"}'),
            ):
                with sqlite3.connect(path) as conn:
                    conn.execute(
                        """CREATE TABLE clinical_facts (
                           fact_id TEXT PRIMARY KEY, source_row_id TEXT,
                           source_kind TEXT, source_id TEXT, short_title TEXT,
                           subject_id TEXT, concept TEXT, value_text TEXT,
                           provenance_json TEXT)"""
                    )
                    conn.execute(
                        """INSERT INTO clinical_facts VALUES
                           (?, ?, 'cda', 'cda:tcgakirc', 'TCGA-KIRC',
                            'TCGA-BP-4161', 'race', 'White', ?)""",
                        (fact_id, source_row_id, provenance),
                    )
            result = subprocess.run(
                [
                    sys.executable, str(SCRIPT), "--clinical-new", str(new),
                    "--clinical-old", str(old), "--json-out", str(report),
                    "--fail-on-unexplained-high",
                ],
                text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(report.read_text())
            facts = next(
                row for row in payload["comparisons"]
                if row["table"] == "clinical_facts"
            )
            self.assertEqual(
                (facts["added"], facts["removed"], facts["modified"]),
                (0, 0, 0),
            )
            self.assertEqual(payload["semantic_changes"], [])
            self.assertEqual(payload["unexplained_high_severity"], [])
            self.assertEqual(
                payload["primary_key_migrations"][0]["gate_status"],
                "nonsemantic_cda_identity_migration",
            )

    def test_opaque_fact_ids_inside_provenance_are_nonsemantic(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / "old.sqlite"
            new = root / "new.sqlite"
            report = root / "report.json"
            for path, source_fact_id, source_row_id in (
                (old, "legacy-fact", "legacy-row"),
                (new, "stable-fact", "stable-row"),
            ):
                provenance = json.dumps({
                    "original_facts": [{
                        "fact_id": source_fact_id,
                        "source_row_id": source_row_id,
                        "value_text": "Stage I",
                    }],
                    "relationship_id": "relationship-1",
                })
                with sqlite3.connect(path) as conn:
                    conn.execute(
                        """CREATE TABLE clinical_facts (
                           fact_id TEXT PRIMARY KEY, source_row_id TEXT,
                           source_kind TEXT, value_text TEXT,
                           provenance_json TEXT)"""
                    )
                    conn.execute(
                        "INSERT INTO clinical_facts VALUES (?, ?, ?, ?, ?)",
                        ("inherited-fact", "inherited-row",
                         "tcia_collection_subject_inheritance", "Stage I",
                         provenance),
                    )
            result = subprocess.run(
                [
                    sys.executable, str(SCRIPT), "--clinical-new", str(new),
                    "--clinical-old", str(old), "--json-out", str(report),
                    "--fail-on-unexplained-high",
                ],
                text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(report.read_text())
            facts = next(
                row for row in payload["comparisons"]
                if row["table"] == "clinical_facts"
            )
            self.assertEqual(facts["modified"], 0)
            self.assertEqual(payload["semantic_changes"], [])

    def test_inherited_fact_identity_migration_is_nonsemantic(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / "old.sqlite"
            new = root / "new.sqlite"
            report = root / "report.json"
            for path, fact_id, source_row_id in (
                (old, "legacy-inherited", "legacy-row"),
                (new, "stable-inherited", "stable-row"),
            ):
                with sqlite3.connect(path) as conn:
                    conn.execute(
                        """CREATE TABLE clinical_facts (
                           fact_id TEXT PRIMARY KEY, source_row_id TEXT,
                           source_kind TEXT, source_id TEXT, short_title TEXT,
                           subject_id TEXT, concept TEXT, value_text TEXT,
                           provenance_json TEXT)"""
                    )
                    conn.execute(
                        """INSERT INTO clinical_facts VALUES
                           (?, ?, 'tcia_collection_subject_inheritance',
                            'tcia-inheritance:result:source', 'RESULT', 'P-1',
                            'stage', 'Stage I', '{}')""",
                        (fact_id, source_row_id),
                    )
            result = subprocess.run(
                [
                    sys.executable, str(SCRIPT), "--clinical-new", str(new),
                    "--clinical-old", str(old), "--json-out", str(report),
                    "--fail-on-unexplained-high",
                ],
                text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(report.read_text())
            self.assertEqual(payload["semantic_changes"], [])
            self.assertEqual(
                payload["primary_key_migrations"][0]["gate_status"],
                "nonsemantic_inherited_identity_migration",
            )

    def test_wordpress_fact_identity_migration_is_nonsemantic(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / "old.sqlite"
            new = root / "new.sqlite"
            report = root / "report.json"
            for path, fact_id, source_row_id in (
                (old, "legacy-wordpress", "legacy-row"),
                (new, "stable-wordpress", "stable-row"),
            ):
                with sqlite3.connect(path) as conn:
                    conn.execute(
                        """CREATE TABLE clinical_facts (
                           fact_id TEXT PRIMARY KEY, source_row_id TEXT,
                           source_kind TEXT, source_id TEXT, short_title TEXT,
                           subject_id TEXT, concept TEXT, value_text TEXT,
                           provenance_json TEXT)"""
                    )
                    conn.execute(
                        """INSERT INTO clinical_facts VALUES
                           (?, ?, 'wordpress_dataset_inference',
                            'wordpress-dataset:nlst', 'NLST', '209014',
                            'primary_site', 'Chest', '{}')""",
                        (fact_id, source_row_id),
                    )
            result = subprocess.run(
                [
                    sys.executable, str(SCRIPT), "--clinical-new", str(new),
                    "--clinical-old", str(old), "--json-out", str(report),
                    "--fail-on-unexplained-high",
                ],
                text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(report.read_text())
            self.assertEqual(payload["semantic_changes"], [])
            self.assertEqual(
                payload["primary_key_migrations"][0]["gate_status"],
                "nonsemantic_wordpress_identity_migration",
            )

    def test_official_clinical_fact_identity_migration_is_nonsemantic(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / "old.sqlite"
            new = root / "new.sqlite"
            report = root / "report.json"
            for path, fact_id, source_row_id in (
                (old, "legacy-official", "legacy-row"),
                (new, "stable-official", "stable-row"),
            ):
                with sqlite3.connect(path) as conn:
                    conn.execute(
                        """CREATE TABLE clinical_facts (
                           fact_id TEXT PRIMARY KEY, source_row_id TEXT,
                           source_kind TEXT, source_id TEXT, short_title TEXT,
                           subject_id TEXT, concept TEXT, value_text TEXT,
                           provenance_json TEXT)"""
                    )
                    conn.execute(
                        """INSERT INTO clinical_facts VALUES
                           (?, ?, 'tcia_clinical_download',
                            'tcia-download:burdenkogbmprogression:41637',
                            'Burdenko-GBM-Progression', 'Burdenko-GBM-001',
                            'sex_at_birth', 'F', ?)""",
                        (
                            fact_id,
                            source_row_id,
                            json.dumps({"source_row_id": source_row_id}),
                        ),
                    )
            result = subprocess.run(
                [
                    sys.executable, str(SCRIPT), "--clinical-new", str(new),
                    "--clinical-old", str(old), "--json-out", str(report),
                    "--fail-on-unexplained-high",
                ],
                text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(report.read_text())
            facts = next(
                row for row in payload["comparisons"]
                if row["table"] == "clinical_facts"
            )
            self.assertEqual(
                (facts["added"], facts["removed"], facts["modified"]),
                (0, 0, 0),
            )
            self.assertEqual(payload["semantic_changes"], [])
            self.assertEqual(
                payload["primary_key_migrations"][0]["gate_status"],
                "nonsemantic_official_clinical_identity_migration",
            )

    def test_idc_fact_row_position_preserves_audit_and_does_not_gate(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old, new, report = (root / name for name in ("old.sqlite", "new.sqlite", "report.json"))
            for path, position in ((old, 2), (new, 13)):
                with sqlite3.connect(path) as conn:
                    conn.execute("""CREATE TABLE clinical_facts (
                        fact_id TEXT PRIMARY KEY, source_kind TEXT, source_row_id TEXT,
                        value_text TEXT, provenance_json TEXT)""")
                    conn.execute(
                        "INSERT INTO clinical_facts VALUES ('fact', 'idc_clinical', 'row', 'Stage II', ?)",
                        (json.dumps({"row_number": position, "table_name": "tcga_clinical"}),),
                    )
            command = [
                sys.executable, str(SCRIPT), "--clinical-new", str(new), "--clinical-old",
                str(old), "--json-out", str(report), "--fail-on-unexplained-high",
            ]
            result = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(json.loads(report.read_text())["semantic_changes"], [])
            with sqlite3.connect(new) as conn:
                self.assertEqual(conn.execute(
                    "SELECT json_extract(provenance_json, '$.row_number') FROM clinical_facts"
                ).fetchone()[0], 13)
                conn.execute("UPDATE clinical_facts SET value_text = 'Stage III'")
            result = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            changes = json.loads(report.read_text())["unexplained_high_severity_changes"]
            self.assertEqual([(row["table"], row["change_kind"]) for row in changes],
                             [("clinical_facts", "modified")])
            with sqlite3.connect(new) as conn:
                conn.execute(
                    """UPDATE clinical_facts SET value_text='Stage II',
                       provenance_json=json_set(provenance_json, '$.table_name', 'another_table')"""
                )
            result = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)

    def test_repeated_official_clinical_fact_migrations_pair_as_multiset(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / "old.sqlite"
            new = root / "new.sqlite"
            report = root / "report.json"
            for path, prefix in ((old, "legacy"), (new, "current")):
                with sqlite3.connect(path) as conn:
                    conn.execute(
                        """CREATE TABLE clinical_facts (
                           fact_id TEXT PRIMARY KEY, source_row_id TEXT,
                           source_kind TEXT, source_id TEXT, short_title TEXT,
                           subject_id TEXT, concept TEXT, value_text TEXT,
                           provenance_json TEXT)"""
                    )
                    conn.executemany(
                        """INSERT INTO clinical_facts VALUES
                           (?, ?, 'tcia_clinical_download', 'source', 'DATASET',
                            'P-1', 'finding', 'same', ?)""",
                        [
                            (
                                f"{prefix}-fact-{index}",
                                f"{prefix}-row-{index}",
                                json.dumps({"source_row_id": f"{prefix}-row-{index}"}),
                            )
                            for index in range(2)
                        ],
                    )
            result = subprocess.run(
                [
                    sys.executable, str(SCRIPT), "--clinical-new", str(new),
                    "--clinical-old", str(old), "--json-out", str(report),
                    "--fail-on-unexplained-high",
                ],
                text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(report.read_text())
            facts = next(
                row for row in payload["comparisons"]
                if row["table"] == "clinical_facts"
            )
            self.assertEqual(
                (facts["added"], facts["removed"], facts["modified"]),
                (0, 0, 0),
            )
            self.assertEqual(payload["semantic_changes"], [])
            self.assertEqual(len(payload["primary_key_migrations"]), 2)
            self.assertEqual(
                {
                    row["gate_status"]
                    for row in payload["primary_key_migrations"]
                },
                {"nonsemantic_official_clinical_identity_migration"},
            )

    def test_repeated_inherited_fact_migrations_pair_as_multiset(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / "old.sqlite"
            new = root / "new.sqlite"
            report = root / "report.json"
            for path, prefix in ((old, "legacy"), (new, "current")):
                with sqlite3.connect(path) as conn:
                    conn.execute(
                        """CREATE TABLE clinical_facts (
                           fact_id TEXT PRIMARY KEY, source_row_id TEXT,
                           source_kind TEXT, source_id TEXT, short_title TEXT,
                           subject_id TEXT, concept TEXT, value_text TEXT,
                           provenance_json TEXT)"""
                    )
                    conn.executemany(
                        """INSERT INTO clinical_facts VALUES
                           (?, ?, 'tcia_collection_subject_inheritance',
                            'source', 'DATASET', 'P-1', 'finding', 'same', ?)""",
                        [
                            (
                                f"{prefix}-fact-{index}",
                                f"{prefix}-row-{index}",
                                json.dumps({"source_fact_id": f"{prefix}-fact-{index}"}),
                            )
                            for index in range(2)
                        ],
                    )
            result = subprocess.run(
                [
                    sys.executable, str(SCRIPT), "--clinical-new", str(new),
                    "--clinical-old", str(old), "--json-out", str(report),
                    "--fail-on-unexplained-high",
                ],
                text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(report.read_text())
            facts = next(
                row for row in payload["comparisons"]
                if row["table"] == "clinical_facts"
            )
            self.assertEqual(
                (facts["added"], facts["removed"], facts["modified"]),
                (0, 0, 0),
            )
            self.assertEqual(len(payload["primary_key_migrations"]), 2)
            self.assertEqual(
                {
                    row["gate_status"]
                    for row in payload["primary_key_migrations"]
                },
                {"nonsemantic_inherited_identity_migration"},
            )

    def test_multiset_identity_migration_count_imbalance_remains_gated(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / "old.sqlite"
            new = root / "new.sqlite"
            report = root / "report.json"
            for path, prefix, count in (
                (old, "legacy", 2),
                (new, "current", 1),
            ):
                with sqlite3.connect(path) as conn:
                    conn.execute(
                        """CREATE TABLE clinical_facts (
                           fact_id TEXT PRIMARY KEY, source_row_id TEXT,
                           source_kind TEXT, source_id TEXT, short_title TEXT,
                           subject_id TEXT, concept TEXT, value_text TEXT,
                           provenance_json TEXT)"""
                    )
                    conn.executemany(
                        """INSERT INTO clinical_facts VALUES
                           (?, ?, 'tcia_collection_subject_inheritance',
                            'source', 'DATASET', 'P-1', 'finding', 'same', '{}')""",
                        [
                            (f"{prefix}-fact-{index}", f"{prefix}-row-{index}")
                            for index in range(count)
                        ],
                    )
            result = subprocess.run(
                [
                    sys.executable, str(SCRIPT), "--clinical-new", str(new),
                    "--clinical-old", str(old), "--json-out", str(report),
                    "--fail-on-unexplained-high",
                ],
                text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 2)
            payload = json.loads(report.read_text())
            facts = next(
                row for row in payload["comparisons"]
                if row["table"] == "clinical_facts"
            )
            self.assertEqual(
                (facts["added"], facts["removed"], facts["modified"]),
                (0, 1, 0),
            )
            self.assertEqual(len(payload["primary_key_migrations"]), 1)
            self.assertEqual(len(payload["unexplained_high_severity"]), 1)

    def test_official_clinical_fact_value_change_remains_gated(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / "old.sqlite"
            new = root / "new.sqlite"
            report = root / "report.json"
            for path, fact_id, source_row_id, value in (
                (old, "legacy-official", "legacy-row", "F"),
                (new, "stable-official", "stable-row", "M"),
            ):
                with sqlite3.connect(path) as conn:
                    conn.execute(
                        """CREATE TABLE clinical_facts (
                           fact_id TEXT PRIMARY KEY, source_row_id TEXT,
                           source_kind TEXT, source_id TEXT, short_title TEXT,
                           subject_id TEXT, concept TEXT, value_text TEXT,
                           provenance_json TEXT)"""
                    )
                    conn.execute(
                        """INSERT INTO clinical_facts VALUES
                           (?, ?, 'tcia_clinical_download', 'source', 'DATASET',
                            'P-1', 'sex_at_birth', ?, '{}')""",
                        (fact_id, source_row_id, value),
                    )
            result = subprocess.run(
                [
                    sys.executable, str(SCRIPT), "--clinical-new", str(new),
                    "--clinical-old", str(old), "--json-out", str(report),
                    "--fail-on-unexplained-high",
                ],
                text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 2)
            payload = json.loads(report.read_text())
            self.assertEqual(len(payload["unexplained_high_severity"]), 2)
            self.assertEqual(payload["primary_key_migrations"], [])

    def test_strict_gate_requires_exact_single_use_pk_kind_and_digests(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / "old.sqlite"
            new = root / "new.sqlite"
            explanations = root / "corrections.sqlite"
            empty_explanations = root / "empty-explanations.json"
            report = root / "report.json"
            self._public(old, [("a", "A", "raw-a")])
            self._public(new, [("a", "A2", "raw-a")])
            empty_explanations.write_text(
                json.dumps({"schema_version": 3, "explanations": []})
            )
            registry.build_registry(
                explanations,
                observed_at="2026-09-11T00:00:00Z",
                semantic_explanations=empty_explanations,
            )
            spec = change_report.PROFILES["public"][0]
            with sqlite3.connect(old) as old_conn, sqlite3.connect(new) as new_conn:
                old_digest = next(change_report.keyed_row_digests(old_conn, spec))[1]
                new_digest = next(change_report.keyed_row_digests(new_conn, spec))[1]
            with sqlite3.connect(explanations) as conn:
                effect_id, revision_id = conn.execute(
                    """SELECT e.effect_id,e.revision_id FROM correction_effects e
                       JOIN correction_decisions d USING(revision_id)
                       JOIN correction_cases c ON c.current_revision_id=d.revision_id
                       WHERE d.status='approved' LIMIT 1"""
                ).fetchone()
                conn.execute(
                    """UPDATE correction_effects
                       SET artifact='public_non_dicom',entity_table='public_non_dicom_assets',
                           entity_id=?,effect_kind='modified',before_sha256=?,
                           after_sha256=?,effect_status='approved'
                       WHERE effect_id=?""",
                    (json.dumps([["asset_id", "a"]]), old_digest, new_digest, effect_id),
                )
                conn.commit()

            command = [
                sys.executable, str(SCRIPT), "--public-new", str(new),
                "--public-old", str(old), "--explanations-db", str(explanations),
                "--json-out", str(report), "--fail-on-unexplained-high",
            ]
            exact = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(exact.returncode, 0, exact.stdout + exact.stderr)
            payload = json.loads(report.read_text())
            self.assertEqual(payload["semantic_explanations"]["consumed_effect_ids"], [effect_id])

            with sqlite3.connect(explanations) as conn:
                conn.execute(
                    "UPDATE correction_effects SET entity_id=? WHERE effect_id=?",
                    (json.dumps([["wrong_key", "a"]]), effect_id),
                )
                conn.commit()
            partial = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(partial.returncode, 2)

            with sqlite3.connect(explanations) as conn:
                conn.execute(
                    "UPDATE correction_effects SET entity_id=? WHERE effect_id=?",
                    (json.dumps([["asset_id", "a"]]), effect_id),
                )
                values = conn.execute(
                    "SELECT * FROM correction_effects WHERE effect_id=?", (effect_id,)
                ).fetchone()
                conn.execute(
                    "INSERT INTO correction_effects VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("duplicate-effect", *values[1:]),
                )
                conn.commit()
            duplicate = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(duplicate.returncode, 2)
            self.assertTrue(json.loads(report.read_text())["semantic_explanations"]["duplicate_matches"])

    def test_scoped_aggregate_accepts_exact_rows_and_leaves_other_changes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = root / "corrections.sqlite"
            declarations = root / "explanations.json"
            common = {"artifact": "clinical", "table": "clinical_facts"}
            approved = dict(common, primary_key=[["fact_id", "a"]], change_kind="modified",
                            before_sha256="a" * 64, after_sha256="b" * 64)
            separate_change = dict(approved, primary_key=[["fact_id", "b"]])
            addition = dict(approved, primary_key=[["fact_id", "c"]], change_kind="added",
                            before_sha256="")
            batch = {
                "batch_id": "verified-subset", "reviewer": "test",
                "approved_at": "2026-09-17T18:30:00Z", "rationale": "Fixture",
                "evidence_id": "test", "evidence": "Fixture",
                "artifact": "clinical", "entity_table": "clinical_facts",
                "change_count": 1, "change_kind_counts": {"modified": 1},
                "changes_sha256": change_report.aggregate_explanation_identity([approved]),
                "negative_scope": ["only the exact row"],
                "excluded_primary_keys": [separate_change["primary_key"]],
            }
            declarations.write_text(json.dumps({
                "schema_version": 4, "explanations": [], "aggregate_explanation_batches": [batch],
            }))
            registry.build_registry(db, semantic_explanations=declarations,
                                    observed_at="2026-09-17T18:30:00Z")
            effects, aggregates, malformed = change_report.load_explanations(db, allowed_artifacts={"clinical"})
            self.assertEqual(malformed, [])
            consumed, duplicates, unexplained, unused = change_report.match_semantic_explanations(
                [approved, separate_change, addition], effects, aggregates,
            )
            self.assertEqual(len(consumed), 1)
            self.assertEqual((duplicates, unexplained, unused), ([], [separate_change, addition], []))
            changed_hash = dict(approved, after_sha256="d" * 64)
            consumed, _, unexplained, unused = change_report.match_semantic_explanations(
                [changed_hash, separate_change, addition], effects, aggregates,
            )
            self.assertEqual((consumed, unexplained, len(unused)), ([], [changed_hash, separate_change, addition], 1))
            consumed, duplicates, unexplained, unused = change_report.match_semantic_explanations(
                [approved, separate_change], effects, [*aggregates, dict(aggregates[0], effect_id="overlap")],
            )
            self.assertEqual(consumed, [])
            self.assertEqual(len(duplicates), 2)
            self.assertEqual(unexplained, [approved, separate_change])
            self.assertEqual(len(unused), 2)

    def test_aggregate_explanation_requires_exact_table_count_and_change_digest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / "old.sqlite"
            new = root / "new.sqlite"
            explanations = root / "corrections.sqlite"
            empty_explanations = root / "empty-explanations.json"
            report = root / "report.json"
            self._public(old, [("a", "A", "raw-a")])
            self._public(new, [("a", "A2", "raw-a")])
            empty_explanations.write_text(
                json.dumps({"schema_version": 4, "explanations": []})
            )
            registry.build_registry(
                explanations,
                observed_at="2026-09-17T18:30:00Z",
                semantic_explanations=empty_explanations,
            )
            command = [
                sys.executable, str(SCRIPT), "--public-new", str(new),
                "--public-old", str(old), "--explanations-db", str(explanations),
                "--json-out", str(report), "--fail-on-unexplained-high",
            ]
            initial = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(initial.returncode, 2)
            changes = json.loads(report.read_text())["semantic_changes"]
            fingerprint = change_report.aggregate_explanation_identity(changes)
            with sqlite3.connect(explanations) as conn:
                effect_id = conn.execute(
                    """SELECT e.effect_id FROM correction_effects e
                         JOIN correction_decisions d USING(revision_id)
                         JOIN correction_cases c ON c.current_revision_id=d.revision_id
                        WHERE d.status='approved' LIMIT 1"""
                ).fetchone()[0]
                conn.execute(
                    """UPDATE correction_effects
                          SET artifact='public_non_dicom',
                              entity_table='public_non_dicom_assets',entity_id=?,
                              effect_kind='added',before_sha256='',after_sha256=?,
                              effect_status='approved'
                        WHERE effect_id=?""",
                    (json.dumps([
                        ["semantic_change_batch_sha256", fingerprint],
                        ["change_count", str(len(changes))],
                    ]), fingerprint, effect_id),
                )
                conn.commit()
            exact = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(exact.returncode, 0, exact.stdout + exact.stderr)
            self.assertEqual(
                json.loads(report.read_text())["semantic_explanations"]["consumed_effect_ids"],
                [effect_id],
            )
            with sqlite3.connect(explanations) as conn:
                conn.execute(
                    "UPDATE correction_effects SET after_sha256=? WHERE effect_id=?",
                    ("f" * 64, effect_id),
                )
                conn.commit()
            tampered = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(tampered.returncode, 2)

    def test_correction_meta_ignores_build_time_and_health_details_but_gates_status(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / "old.sqlite"
            same = root / "same.sqlite"
            changed = root / "changed.sqlite"
            self._correction_meta(old, "2026-09-10T00:00:00Z", "verified_current")
            self._correction_meta(same, "2026-09-11T00:00:00Z", "verified_current")
            self._correction_meta(changed, "2026-09-11T00:00:00Z", "degraded")
            with sqlite3.connect(same) as conn:
                conn.execute(
                    "UPDATE registry_meta SET value=? WHERE key='source_health_json'",
                    (json.dumps({
                        "status": "verified_current",
                        "generated_at_utc": "2026-09-11T00:00:00Z",
                        "manifest_sha256": "new-manifest",
                    }),),
                )
                conn.commit()
            unchanged = subprocess.run(
                [sys.executable, str(SCRIPT), "--correction-new", str(same),
                 "--correction-old", str(old), "--fail-on-unexplained-high"],
                text=True, capture_output=True,
            )
            self.assertEqual(unchanged.returncode, 0, unchanged.stdout + unchanged.stderr)
            degraded = subprocess.run(
                [sys.executable, str(SCRIPT), "--correction-new", str(changed),
                 "--correction-old", str(old), "--fail-on-unexplained-high"],
                text=True, capture_output=True,
            )
            self.assertEqual(degraded.returncode, 2)
            self.assertIn("correction_registry.registry_meta", degraded.stdout)

    def test_workflow_predecessor_without_optional_report_hash_is_nonblocking(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old, new = root / "old.sqlite", root / "new.sqlite"
            report = root / "report.json"
            fingerprint = "a" * 64
            registry.build_registry(old, observed_at="2026-10-19T00:00:00Z")
            shutil.copy2(old, new)
            # Match the scheduled source workflow: the report hash is omitted.
            registry.link_release(
                new, release_fingerprint=fingerprint,
                release_tag=f"tcia-metadata-v2-2026.10.19-{fingerprint[:12]}",
                source_health="verified_current",
                observed_at="2026-10-20T00:00:00Z",
            )
            command = [
                sys.executable, str(SCRIPT), "--correction-new", str(new),
                "--correction-old", str(old), "--baseline-fingerprint", fingerprint,
                "--json-out", str(report), "--fail-on-unexplained-high",
            ]
            result = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            payload = json.loads(report.read_text())
            self.assertEqual(payload["unexplained_high_severity"], [])
            self.assertEqual(payload["accepted_predecessor_links"][0]["change_report_sha256"], "")

            pristine = new.read_bytes()
            for sql in (
                "UPDATE correction_releases SET change_report_sha256='malformed'",
                "UPDATE correction_releases SET source_health='unverified'",
                "UPDATE correction_releases SET decision_set_sha256='wrong'",
                "UPDATE correction_releases SET release_tag='unrelated-release'",
                "DELETE FROM correction_release_revisions WHERE revision_id="
                "(SELECT revision_id FROM correction_release_revisions LIMIT 1)",
                "UPDATE correction_releases SET last_seen_at='2026-10-21T00:00:00Z'",
            ):
                with self.subTest(mutation=sql):
                    new.write_bytes(pristine)
                    with sqlite3.connect(new) as conn:
                        conn.execute(sql)
                    rejected = subprocess.run(command, text=True, capture_output=True)
                    self.assertEqual(rejected.returncode, 2, rejected.stdout + rejected.stderr)
                    self.assertEqual(json.loads(report.read_text())["accepted_predecessor_links"], [])

    def test_exact_healthy_predecessor_link_is_nonblocking(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / "old.sqlite"
            new = root / "new.sqlite"
            report = root / "report.json"
            fingerprint = "a" * 64
            registry.build_registry(old, observed_at="2026-10-19T00:00:00Z")
            shutil.copy2(old, new)
            registry.link_release(
                new,
                release_fingerprint=fingerprint,
                release_tag=f"tcia-metadata-v2-2026.10.19-{fingerprint[:12]}",
                source_health="verified_current",
                observed_at="2026-10-20T00:00:00Z",
                change_report_sha256="b" * 64,
            )
            result = subprocess.run(
                [
                    sys.executable, str(SCRIPT),
                    "--correction-new", str(new),
                    "--correction-old", str(old),
                    "--baseline-fingerprint", fingerprint,
                    "--json-out", str(report),
                    "--fail-on-unexplained-high",
                ],
                text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            payload = json.loads(report.read_text())
            self.assertEqual(payload["unexplained_high_severity"], [])
            self.assertEqual(len(payload["accepted_predecessor_links"]), 1)
            accepted = payload["accepted_predecessor_links"][0]
            self.assertEqual(accepted["release_fingerprint"], fingerprint)
            self.assertEqual(
                accepted["accepted_change_count"],
                accepted["active_revision_count"] + 2,
            )

            with sqlite3.connect(new) as conn:
                conn.execute(
                    "UPDATE correction_releases SET source_health='degraded' "
                    "WHERE release_fingerprint=?",
                    (fingerprint,),
                )
                conn.commit()
            rejected = subprocess.run(
                [
                    sys.executable, str(SCRIPT),
                    "--correction-new", str(new),
                    "--correction-old", str(old),
                    "--baseline-fingerprint", fingerprint,
                    "--json-out", str(report),
                    "--fail-on-unexplained-high",
                ],
                text=True, capture_output=True,
            )
            self.assertEqual(rejected.returncode, 2)
            payload = json.loads(report.read_text())
            self.assertEqual(payload["accepted_predecessor_links"], [])
            self.assertTrue(payload["unexplained_high_severity"])

    @staticmethod
    def _public(path: Path, rows: list[tuple[str, str, str]]) -> None:
        conn = sqlite3.connect(path)
        conn.execute(
            "CREATE TABLE public_non_dicom_assets ("
            "asset_id TEXT PRIMARY KEY, modality TEXT, raw_values_json TEXT)"
        )
        conn.executemany("INSERT INTO public_non_dicom_assets VALUES (?,?,?)", rows)
        conn.commit()
        conn.close()

    @staticmethod
    def _correction_meta(path: Path, generated_at: str, source_health: str) -> None:
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE registry_meta (key TEXT PRIMARY KEY, value TEXT)")
        conn.executemany(
            "INSERT INTO registry_meta VALUES (?,?)",
            [
                ("generated_at_utc", generated_at),
                ("source_health", source_health),
                ("source_health_json", json.dumps({"status": source_health})),
                ("active_decision_set_sha256", "same"),
            ],
        )
        conn.commit()
        conn.close()

    @staticmethod
    def _snapshot(path: Path, *, include_new: bool) -> None:
        conn = sqlite3.connect(path)
        conn.executescript(
            """
            CREATE TABLE agent_datasets (
                dataset_type TEXT, short_title TEXT, title TEXT
            );
            CREATE TABLE agent_current_downloads (
                dataset_type TEXT, short_title TEXT, download_id TEXT
            );
            CREATE TABLE agent_datacite_dois (doi TEXT);
            CREATE TABLE agent_pathdb_slides (slide_id TEXT);
            INSERT INTO agent_datasets VALUES
                ('Collection', 'OLD', 'Old Dataset');
            """
        )
        if include_new:
            conn.execute(
                "INSERT INTO agent_datasets VALUES ('Collection', 'NEW', 'New Dataset')"
            )
        conn.commit()
        conn.close()

    @staticmethod
    def _clinical(path: Path, *, include_review: bool) -> None:
        conn = sqlite3.connect(path)
        conn.executescript(
            """
            CREATE TABLE clinical_sources (source_id TEXT);
            CREATE TABLE clinical_downloads (source_id TEXT);
            CREATE TABLE clinical_idc_tables (
                collection_id TEXT, table_name TEXT
            );
            CREATE TABLE clinical_imaging_subjects (subject_key TEXT);
            CREATE TABLE clinical_rows (source_row_id TEXT);
            CREATE TABLE clinical_facts (fact_id TEXT PRIMARY KEY);
            CREATE TABLE clinical_subjects (subject_key TEXT PRIMARY KEY);
            CREATE TABLE clinical_dataset_inferences (
                short_title TEXT,
                concept TEXT,
                raw_value TEXT,
                review_required INTEGER,
                review_reason TEXT,
                review_evidence TEXT,
                screening_signal TEXT,
                candidate_subjects INTEGER,
                subjects_applied INTEGER,
                subjects_suppressed INTEGER
            );
            CREATE TABLE clinical_build_warnings (warning_id INTEGER);
            """
        )
        if include_review:
            conn.execute(
                """INSERT INTO clinical_dataset_inferences VALUES
                   ('SCREEN', 'primary_diagnosis', 'Breast Cancer', 1,
                    'screening_single_diagnosis_without_non_cancer',
                    '', 'title:Screening', 500, 0, 500)"""
            )
            conn.execute(
                """INSERT INTO clinical_dataset_inferences VALUES
                   ('ACRIN-6698', 'primary_diagnosis', 'Breast Cancer', 0,
                    'screening_review_resolved_confirmed_diagnosis',
                    'TCIA confirms invasive breast cancer enrollment.',
                    'detailed_description:screened', 385, 385, 0)"""
            )
        conn.commit()
        conn.close()


if __name__ == "__main__":
    unittest.main()
