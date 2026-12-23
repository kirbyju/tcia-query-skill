from __future__ import annotations

import copy
import importlib.util
import gzip
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path


SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parent
spec = importlib.util.spec_from_file_location(
    "tcia_correction_registry", SCRIPTS / "tcia_correction_registry.py"
)
registry = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(registry)


class CorrectionIdentityTests(unittest.TestCase):
    def test_procedural_policy_fingerprint_ignores_unrelated_module_edits(
        self,
    ) -> None:
        policy = next(
            item
            for item in registry.CLINICAL_PROCEDURAL_POLICIES
            if item["family"] == "ea1141_patient_diagnosis"
        )
        source_path = registry.DEFAULT_CLINICAL_MODULE
        source = source_path.read_text(encoding="utf-8")
        base_module = registry.load_module(source_path)
        base_fingerprint, constants = registry.clinical_procedural_policy_fingerprint(
            base_module, source_path, policy
        )
        self.assertEqual(constants, ["EA1141_GRADE", "EA1141_HANDLED_COLUMNS"])
        with tempfile.TemporaryDirectory() as directory:
            unrelated_path = Path(directory) / "unrelated.py"
            unrelated_path.write_text(
                source + "\nUNRELATED_TEST_SENTINEL = 'changed'\n",
                encoding="utf-8",
            )
            unrelated_module = registry.load_module(unrelated_path)
            unrelated_fingerprint, _ = (
                registry.clinical_procedural_policy_fingerprint(
                    unrelated_module, unrelated_path, policy
                )
            )
            self.assertEqual(unrelated_fingerprint, base_fingerprint)

            relevant_path = Path(directory) / "relevant.py"
            changed = source.replace(
                '"3": "Grade III",', '"3": "Grade III changed",', 1
            )
            self.assertNotEqual(changed, source)
            relevant_path.write_text(changed, encoding="utf-8")
            relevant_module = registry.load_module(relevant_path)
            relevant_fingerprint, _ = (
                registry.clinical_procedural_policy_fingerprint(
                    relevant_module, relevant_path, policy
                )
            )
            self.assertNotEqual(relevant_fingerprint, base_fingerprint)

            function_path = Path(directory) / "function.py"
            function_changed = source.replace(
                'source_id = "tcia-derived:ea1141:screening-pathology"',
                'source_id = "tcia-derived:ea1141:screening-pathology-v2"',
                1,
            )
            self.assertNotEqual(function_changed, source)
            function_path.write_text(function_changed, encoding="utf-8")
            function_module = registry.load_module(function_path)
            function_fingerprint, _ = (
                registry.clinical_procedural_policy_fingerprint(
                    function_module, function_path, policy
                )
            )
            self.assertNotEqual(function_fingerprint, base_fingerprint)

    @staticmethod
    def mark_registry_source_verified(db: Path) -> None:
        with sqlite3.connect(db) as conn:
            conn.execute(
                "UPDATE registry_meta SET value='verified_current' WHERE key='source_health'"
            )
            conn.execute(
                "UPDATE registry_meta SET value=? WHERE key='source_health_json'",
                (registry.canonical_json({"status": "verified_current"}),),
            )
            conn.commit()

    def write_legacy_release_contract(
        self,
        root: Path,
        *,
        schema_version: int = 2,
        include_correction: bool = False,
        corrupt_manifest_digest: bool = False,
    ) -> tuple[Path, Path]:
        assets = {
            "tcia_snapshot.sqlite.gz": {"sha256": "a" * 64, "bytes": 123},
        }
        components: dict[str, object] = {}
        if include_correction:
            assets["tcia_correction_registry.sqlite.gz"] = {
                "sha256": "b" * 64,
                "bytes": 456,
            }
            components["correction_registry"] = {
                "database_asset": "tcia_correction_registry.sqlite.gz"
            }
        manifest = {
            "artifact": "tcia_metadata_v2_bundle",
            "schema_version": schema_version,
            "release_channel": "stable",
            "release_tag": "tcia-metadata-v2-latest",
            "source": {
                "repository": "kirbyju/tcia-query-skill",
                "release_tag": "tcia-metadata-v2-source-latest",
            },
            "producer": {"commit": "1" * 40, "skill_version": "test"},
            "assets": assets,
            "components": components,
            "profiles": {"audit_support": {"assets": list(assets)}},
        }
        fingerprint_payload = {
            key: manifest[key]
            for key in (
                "artifact", "schema_version", "release_channel", "release_tag",
                "source", "producer", "assets",
            )
        }
        fingerprint_payload["assets"] = {
            name: details["sha256"] for name, details in sorted(assets.items())
        }
        manifest["release_fingerprint"] = registry.digest(fingerprint_payload)
        manifest_path = root / "manifest.json"
        manifest_path.write_text(registry.canonical_json(manifest) + "\n")
        release_assets = [
            {
                "name": name,
                "digest": f"sha256:{details['sha256']}",
                "size": details["bytes"],
            }
            for name, details in assets.items()
        ]
        manifest_sha = registry.file_sha256(manifest_path)
        release_assets.append({
            "name": "tcia_metadata_v2_bundle_manifest.json",
            "digest": "sha256:" + ("0" * 64 if corrupt_manifest_digest else manifest_sha),
            "size": manifest_path.stat().st_size,
        })
        release_path = root / "release.json"
        release_path.write_text(json.dumps({
            "tag_name": "tcia-metadata-v2-latest",
            "assets": release_assets,
        }))
        return manifest_path, release_path

    def test_release_package_is_deterministic_hash_pinned_and_queryable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = root / "registry.sqlite"
            first_gzip = root / "first.sqlite.gz"
            second_gzip = root / "second.sqlite.gz"
            first_manifest = root / "first.json"
            second_manifest = root / "second.json"
            registry.build_registry(db, observed_at="2026-09-11T12:00:00Z")
            first = registry.package_registry(
                db, gzip_out=first_gzip, manifest_out=first_manifest
            )
            second = registry.package_registry(
                db, gzip_out=second_gzip, manifest_out=second_manifest
            )
            self.assertEqual(first_gzip.read_bytes(), second_gzip.read_bytes())
            self.assertEqual(first["gzip_sha256"], registry.file_sha256(first_gzip))
            self.assertEqual(first["sqlite_sha256"], registry.file_sha256(db))
            self.assertEqual(first["decision_set_summary"], second["decision_set_summary"])
            self.assertEqual(first["storage_contract"]["profile"], "audit_support")
            unpacked = root / "unpacked.sqlite"
            unpacked.write_bytes(gzip.decompress(first_gzip.read_bytes()))
            self.assertTrue(registry.validate_database(unpacked)["ok"])

    def test_hcc_pk_migration_expands_to_exact_aliases_and_210_effects(self) -> None:
        source = ROOT / "references/correction-semantic-explanations-v1.json"
        payload = json.loads(source.read_text())
        batch = payload["migration_batches"][0]
        self.assertEqual(batch["alias_count"], 105)
        self.assertEqual(batch["effect_count"], 210)
        self.assertEqual(batch["evidence_sha256"], registry.digest(batch["evidence"]))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = root / "registry.sqlite"
            registry.build_registry(db, observed_at="2026-09-11T16:11:16Z")
            with sqlite3.connect(db) as conn:
                revision = conn.execute(
                    """SELECT revision_id,resolution_json FROM correction_decisions
                       WHERE policy_version='semantic-pk-migration-v1'"""
                ).fetchone()
                self.assertIsNotNone(revision)
                resolution = json.loads(revision[1])
                self.assertEqual(resolution["alias_count"], 105)
                self.assertEqual(len(resolution["aliases"]), 105)
                effects = conn.execute(
                    """SELECT entity_id,effect_kind,before_sha256,after_sha256,effect_status
                       FROM correction_effects WHERE revision_id=?""",
                    (revision[0],),
                ).fetchall()
                self.assertEqual(len(effects), 210)
                self.assertTrue(all(row[4] == "approved" for row in effects))
                actual = {(row[0], row[1], row[2], row[3]) for row in effects}
                expected = set()
                for alias in batch["aliases"]:
                    expected.add((
                        registry.canonical_json([["fact_id", alias["old_fact_id"]]]),
                        "removed", alias["old_row_digest"], "",
                    ))
                    expected.add((
                        registry.canonical_json([["fact_id", alias["new_fact_id"]]]),
                        "added", "", alias["new_row_digest"],
                    ))
                self.assertEqual(actual, expected)

    def test_rhuh_exact_change_batches_expand_and_are_digest_pinned(self) -> None:
        source = ROOT / "references/correction-semantic-explanations-v1.json"
        payload = json.loads(source.read_text())
        batches = [
            batch for batch in payload["explanation_batches"]
            if str(batch["batch_id"]).startswith("rhuh-gbm-")
        ]
        changes = [change for batch in batches for change in batch["changes"]]
        self.assertEqual(sum(batch["change_count"] for batch in batches), 200)
        self.assertEqual(len(changes), 200)
        self.assertEqual(
            len({registry.canonical_json(change) for change in changes}), 200
        )
        for batch in batches:
            self.assertEqual(
                batch["changes_sha256"],
                registry.digest(batch["changes"]),
            )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = root / "registry.sqlite"
            scoped = root / "rhuh-explanations.json"
            scoped.write_text(json.dumps({
                "schema_version": payload["schema_version"],
                "explanations": [],
                "explanation_batches": batches,
            }))
            registry.build_registry(
                db,
                observed_at="2026-09-14T12:55:00Z",
                semantic_explanations=scoped,
            )
            with sqlite3.connect(db) as conn:
                effects = conn.execute(
                    """SELECT entity_table,effect_kind,before_sha256,after_sha256
                       FROM correction_effects e
                       JOIN correction_decisions d ON d.revision_id=e.revision_id
                       WHERE d.policy_version='semantic-explanations-v1'
                         AND e.effect_status='approved'
                         AND e.artifact='clinical'"""
                ).fetchall()
            self.assertEqual(len(effects), 200)
            self.assertEqual(
                {(table, kind): sum(1 for row in effects if row[:2] == (table, kind))
                 for table, kind in {row[:2] for row in effects}},
                {
                    ("clinical_facts", "added"): 80,
                    ("clinical_facts", "removed"): 80,
                    ("clinical_subjects", "modified"): 40,
                },
            )

            invalid = copy.deepcopy(payload)
            invalid["explanation_batches"][0]["changes"][0]["after_sha256"] = "f" * 64
            invalid_path = root / "invalid.json"
            invalid_path.write_text(json.dumps(invalid))
            invalid_db = root / "invalid.sqlite"
            with self.assertRaisesRegex(ValueError, "changes_sha256 is invalid"):
                registry.build_registry(
                    invalid_db,
                    observed_at="2026-09-14T12:55:00Z",
                    semantic_explanations=invalid_path,
                )

            mutations = (
                (
                    "old-pk",
                    lambda value: value["migration_batches"][0]["aliases"][0].update(
                        old_fact_id="f" * 64
                    ),
                    "full alias-record digest mismatch",
                ),
                (
                    "row-digest",
                    lambda value: value["migration_batches"][0]["aliases"][0].update(
                        old_row_digest="f" * 64
                    ),
                    "full alias-record digest mismatch",
                ),
                (
                    "evidence",
                    lambda value: value["migration_batches"][0]["evidence"][0].update(
                        artifact_sha256="f" * 64
                    ),
                    "evidence digest mismatch",
                ),
                (
                    "source-scope",
                    lambda value: value["migration_batches"][0]["source_identity"].update(
                        short_title="OTHER"
                    ),
                    "source identity is not exact",
                ),
                (
                    "negative-scope",
                    lambda value: value["migration_batches"][0].update(
                        negative_scope=["no unrelated clinical changes"]
                    ),
                    "negative scope is not exact",
                ),
            )
            for name, mutate, message in mutations:
                with self.subTest(name=name):
                    changed = copy.deepcopy(payload)
                    mutate(changed)
                    tampered = root / f"tampered-{name}.json"
                    tampered.write_text(json.dumps(changed))
                    with self.assertRaisesRegex(ValueError, message):
                        registry.build_registry(
                            root / f"tampered-{name}.sqlite",
                            semantic_explanations=tampered,
                            observed_at="2026-09-11T16:11:16Z",
                        )

            def mutate_value(value):
                if isinstance(value, int):
                    return value + 1
                if isinstance(value, str):
                    return ("e" * 64) if len(value) == 64 else value + "-tampered"
                if isinstance(value, list):
                    return [*value, "tampered"]
                if isinstance(value, dict):
                    return {**value, "tampered": True}
                self.fail(f"unsupported migration test value: {value!r}")

            batch = payload["migration_batches"][0]
            for section in ("aliases", "evidence"):
                for field, original in batch[section][0].items():
                    with self.subTest(section=section, field=field):
                        changed = copy.deepcopy(payload)
                        changed["migration_batches"][0][section][0][field] = mutate_value(
                            original
                        )
                        tampered = root / f"tampered-{section}-{field}.json"
                        tampered.write_text(json.dumps(changed))
                        with self.assertRaises(ValueError):
                            registry.build_registry(
                                root / f"tampered-{section}-{field}.sqlite",
                                semantic_explanations=tampered,
                                observed_at="2026-09-11T16:11:16Z",
                            )

            for field, original in batch.items():
                if field in {"aliases", "evidence"}:
                    continue
                with self.subTest(section="batch", field=field):
                    changed = copy.deepcopy(payload)
                    changed["migration_batches"][0][field] = mutate_value(original)
                    tampered = root / f"tampered-batch-{field}.json"
                    tampered.write_text(json.dumps(changed))
                    with self.assertRaises(ValueError):
                        registry.build_registry(
                            root / f"tampered-batch-{field}.sqlite",
                            semantic_explanations=tampered,
                            observed_at="2026-09-11T16:11:16Z",
                        )

    def test_aggregate_semantic_batches_are_compact_and_approved(self) -> None:
        source = ROOT / "references/correction-semantic-explanations-v1.json"
        payload = json.loads(source.read_text())
        batches = payload["aggregate_explanation_batches"]
        self.assertEqual(payload["schema_version"], 4)
        self.assertEqual(len(batches), 140)
        self.assertEqual(sum(batch["change_count"] for batch in batches), 2828027)
        by_id = {batch["batch_id"]: batch for batch in batches}
        facts = by_id["december-cda-clinical_facts-2026-12-22"]
        subjects = by_id["december-cda-clinical_subjects-2026-12-22"]
        self.assertEqual(facts["change_kind_counts"], {"added": 71158, "removed": 44532, "modified": 21414})
        self.assertEqual(subjects["change_kind_counts"], {"added": 3, "modified": 13353})
        self.assertEqual(
            facts["changes_sha256"],
            "32727e6678c2a6b6f8853a05125858d24222bd02e3f673189878c4c2d73b656d",
        )
        self.assertEqual(
            subjects["changes_sha256"],
            "2073f356f0c77d978f16ed1bfbda5cfa36f5d41fc3c0623fe9c4cfa60daa0042",
        )
        self.assertEqual(
            by_id["pathdb-wordpress-canonical-alias-assets-2026-11-23"]["change_kind_counts"],
            {"added": 171743, "removed": 171743},
        )
        self.assertEqual(
            by_id["pathdb-wordpress-canonical-alias-asset-participants-2026-11-23"]["changes_sha256"],
            "710c499f6647c782165e9d1d9e127e25606e58b47d2135585791bc2315d69bb7",
        )
        self.assertEqual(
            by_id["pathdb-wordpress-canonical-alias-image-metadata-2026-11-23"]["change_count"],
            343486,
        )
        self.assertEqual(
            by_id["exact-open-access-participant-assets-2026-11-20"]["change_kind_counts"],
            {"modified": 30},
        )
        self.assertEqual(
            by_id["manifest-series-scope-clinical-facts-2026-10-21"]["change_kind_counts"],
            {"added": 14081, "modified": 2809},
        )
        self.assertEqual(
            by_id["manifest-series-scope-clinical-subjects-2026-10-21"]["change_kind_counts"],
            {"added": 3546},
        )
        self.assertEqual(
            by_id["cda-september-2026-stable-clinical-facts-2026-10-02"]["change_count"],
            99095,
        )
        self.assertEqual(
            by_id["cda-september-2026-stable-clinical-subjects-2026-10-02"]["change_count"],
            20971,
        )
        self.assertEqual(
            by_id["cda-casefold-resolution-retirement-2026-10-02"]["change_kind_counts"],
            {"removed": 2446},
        )
        self.assertEqual(
            by_id["public-non-dicom-duke-her2-icdc-assets-2026-10-02"]["changes_sha256"],
            "8bf964b0b14ce0d1a58bbeaeab563fae35d0261a0da54ad033417056e592329c",
        )
        self.assertEqual(
            by_id["ucsd-bmets-longitudinal-official-clinical-facts-2026-10-06"]["change_kind_counts"],
            {"added": 895},
        )
        self.assertEqual(
            by_id["ucsd-bmets-longitudinal-official-clinical-subjects-2026-10-06"]["changes_sha256"],
            "8c9dac96e994d991c88f58cf396fbf5fc35b282b6765a7fe714e347bc0df7cd9",
        )
        self.assertEqual(
            by_id["ucsd-bmets-longitudinal-proposal-only-review-cases-2026-10-06"]["change_kind_counts"],
            {"added": 3},
        )
        self.assertEqual(
            by_id["ucsd-bmets-longitudinal-public-nifti-asset-2026-10-06"]["changes_sha256"],
            "1866f82d2da40f485420d0b7cf18d1caff6c998738e7a44ca5e6d1a337fdb38b",
        )
        self.assertEqual(
            by_id["ucsd-bmets-longitudinal-participants-2026-10-06"]["change_kind_counts"],
            {"added": 300},
        )
        self.assertEqual(
            by_id["ucsd-bmets-longitudinal-participant-identifiers-2026-10-06"]["changes_sha256"],
            "98ade9c41fc155389f22f8af69ffef423950fbd9ee80b6096fa69e01fe736e83",
        )
        self.assertEqual(
            by_id["ucsd-bmets-longitudinal-participant-assets-2026-10-06"]["changes_sha256"],
            "3d90ee8d4c2b80a35d08155b318f28f71e8e7787f00f4881a23775d2f5463824",
        )
        self.assertEqual(
            by_id["lidc-annot-nlst501-aspera-route-public-asset-2026-10-08"]["change_kind_counts"],
            {"modified": 1},
        )
        self.assertEqual(
            by_id["lidc-annot-nlst501-aspera-route-participant-identifiers-2026-10-08"]["changes_sha256"],
            "516c6e0d369033f638c0211eb1d42db332adfc69d9dcaeeab65b578409a3d65d",
        )
        self.assertEqual(
            by_id["lidc-annot-nlst501-aspera-route-participant-assets-2026-10-08"]["change_kind_counts"],
            {"added": 1002, "removed": 501},
        )
        self.assertEqual(
            by_id["reviewed-current-public-assets-2026-10-24"]["changes_sha256"],
            "dade363c9bddd443f646e7839f7f891cac39f21e3f4601f1660f7f2ccfc3844d",
        )
        self.assertEqual(
            by_id["reviewed-current-participants-2026-10-24"]["change_kind_counts"],
            {"added": 87, "removed": 35536, "modified": 2973},
        )
        filename_batch = by_id[
            "healthy-total-body-cts-nifti-filename-correction-2026-10-01"
        ]
        self.assertEqual(filename_batch["artifact"], "correction_registry")
        self.assertEqual(filename_batch["entity_table"], "correction_cases")
        self.assertEqual(filename_batch["change_kind_counts"], {"added": 1})
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "registry.sqlite"
            registry.build_registry(db, observed_at="2026-09-17T18:30:00Z")
            with sqlite3.connect(db) as conn:
                effects = conn.execute(
                    """SELECT e.entity_id,e.effect_kind,e.after_sha256,e.effect_status
                         FROM correction_effects e
                         JOIN correction_decisions d USING(revision_id)
                        WHERE d.policy_version='semantic-aggregate-explanations-v1'"""
                ).fetchall()
            self.assertEqual(len(effects), len(batches))
            self.assertTrue(all(row[1] == "added" for row in effects))
            self.assertTrue(all(row[2] and row[3] == "approved" for row in effects))

            invalid = copy.deepcopy(payload)
            invalid["aggregate_explanation_batches"][0]["change_count"] += 1
            invalid_path = Path(directory) / "invalid-aggregate.json"
            invalid_path.write_text(json.dumps(invalid))
            with self.assertRaisesRegex(ValueError, "batch contract is invalid"):
                registry.build_registry(
                    Path(directory) / "invalid.sqlite",
                    observed_at="2026-09-17T18:30:00Z",
                    semantic_explanations=invalid_path,
                )

    def test_initial_registry_bootstrap_is_exact_auditable_and_one_time(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = root / "registry.sqlite"
            evidence = root / "bootstrap.json"
            registry.build_registry(db, observed_at="2026-09-11T12:00:00Z")
            self.mark_registry_source_verified(db)
            manifest, release = self.write_legacy_release_contract(root)
            result = registry.record_initial_registry_bootstrap(
                db,
                prior_manifest_path=manifest,
                prior_release_json_path=release,
                evidence_out=evidence,
                observed_at="2026-09-11T12:01:00Z",
            )
            self.assertTrue(result["ok"])
            payload = json.loads(evidence.read_text())
            self.assertEqual(
                payload["initial_registry"]["decision_set_sha256"],
                result["decision_set_sha256"],
            )
            self.assertEqual(payload["authorization_scope"], {
                "allows_initial_registry_baseline": True,
                "allows_metadata_row_changes": False,
                "allows_future_missing_or_corrupt_registry": False,
            })
            self.assertEqual(payload["baseline_mode"], {
                "reason": "component_absent_in_verified_prior_contract",
                "gating_disposition": "baseline_established_not_compared",
            })
            self.assertTrue(registry.validate_database(db)["ok"])
            packaged = registry.package_registry(
                db,
                gzip_out=root / "registry.sqlite.gz",
                manifest_out=root / "registry-manifest.json",
            )
            self.assertEqual(
                packaged["provenance"]["initial_registry_bootstrap_evidence_sha256"],
                result["evidence_sha256"],
            )
            with self.assertRaisesRegex(ValueError, "already recorded"):
                registry.record_initial_registry_bootstrap(
                    db,
                    prior_manifest_path=manifest,
                    prior_release_json_path=release,
                    evidence_out=evidence,
                    observed_at="2026-09-11T12:02:00Z",
                )

    def test_initial_registry_bootstrap_remains_valid_after_reviewed_decisions_change(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = root / "registry.sqlite"
            registry.build_registry(db, observed_at="2026-09-11T12:00:00Z")
            self.mark_registry_source_verified(db)
            manifest, release = self.write_legacy_release_contract(root)
            bootstrap = registry.record_initial_registry_bootstrap(
                db,
                prior_manifest_path=manifest,
                prior_release_json_path=release,
                evidence_out=root / "bootstrap.json",
                observed_at="2026-09-11T12:01:00Z",
            )
            registry.link_release(
                db,
                release_fingerprint="e" * 64,
                release_tag="initial-correction-registry-release",
                source_health="verified_current",
                observed_at="2026-09-11T12:02:00Z",
            )
            with sqlite3.connect(db) as conn:
                registry.make_reviewed_decision(
                    conn,
                    source_kind="clinical_normalization",
                    dataset_type="Collection",
                    short_title="NEW-REVIEW",
                    decision_type="display_mapping",
                    target="raw:X",
                    status="approved",
                    reviewer="curator",
                    reviewed_at="2026-09-12T00:00:00Z",
                    rationale="A later independently reviewed mapping.",
                    resolution={"value": "X"},
                    expected_effects=[{
                        "artifact": "clinical",
                        "entity_table": "clinical_facts",
                        "field_name": "value_resolved",
                        "effect_kind": "resolve",
                        "after": "X",
                    }],
                    evidence=[{
                        "source_record_id": "later-source",
                        "excerpt": "X means X.",
                    }],
                )
                conn.commit()
                self.assertNotEqual(
                    registry.decision_set_digest(conn),
                    bootstrap["decision_set_sha256"],
                )
            self.assertTrue(registry.validate_database(db)["ok"])

            with sqlite3.connect(db) as conn:
                conn.execute("DELETE FROM correction_releases")
                conn.commit()
            validation = registry.validate_database(db)
            self.assertFalse(validation["ok"])
            self.assertIn(
                "invalid initial-registry bootstrap evidence: "
                "bootstrap decision-set digest mismatch",
                validation["errors"],
            )

    def test_initial_registry_bootstrap_rejects_nonlegacy_or_unverified_state(self) -> None:
        cases = (
            ("schema3", {"schema_version": 3}, "schema-2"),
            ("existing-component", {"include_correction": True}, "already publishes"),
            ("bad-release-digest", {"corrupt_manifest_digest": True}, "digest mismatch"),
        )
        for label, options, expected in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                db = root / "registry.sqlite"
                registry.build_registry(db, observed_at="2026-09-11T12:00:00Z")
                manifest, release = self.write_legacy_release_contract(root, **options)
                with self.assertRaisesRegex(ValueError, expected):
                    registry.record_initial_registry_bootstrap(
                        db,
                        prior_manifest_path=manifest,
                        prior_release_json_path=release,
                        evidence_out=root / "bootstrap.json",
                        observed_at="2026-09-11T12:01:00Z",
                    )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = root / "registry.sqlite"
            registry.build_registry(db, observed_at="2026-09-11T12:00:00Z")
            manifest, release = self.write_legacy_release_contract(root)
            with self.assertRaisesRegex(ValueError, "requires verified_current"):
                registry.record_initial_registry_bootstrap(
                    db,
                    prior_manifest_path=manifest,
                    prior_release_json_path=release,
                    evidence_out=root / "bootstrap.json",
                    observed_at="2026-09-11T12:01:00Z",
                )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = root / "registry.sqlite"
            registry.build_registry(db, observed_at="2026-09-11T12:00:00Z")
            registry.link_release(
                db,
                release_fingerprint="f" * 64,
                release_tag="immutable",
                source_health="verified_current",
                observed_at="2026-09-11T12:00:00Z",
            )
            manifest, release = self.write_legacy_release_contract(root)
            with self.assertRaisesRegex(ValueError, "forbidden after a release link"):
                registry.record_initial_registry_bootstrap(
                    db,
                    prior_manifest_path=manifest,
                    prior_release_json_path=release,
                    evidence_out=root / "bootstrap.json",
                    observed_at="2026-09-11T12:01:00Z",
                )

    def test_stable_promotion_waivers_are_exact_current_and_single_use(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "registry.sqlite"
            registry.build_registry(db, observed_at="2026-09-11T12:00:00Z")
            with sqlite3.connect(db) as conn:
                validation_id = "release-validation"
                conn.execute(
                    "INSERT INTO correction_validations VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (validation_id, None, "row-change", "v1", "high", "failed",
                     "{}", "{}", "a" * 64, "2026-09-11T11:00:00Z", "", "test"),
                )
                conn.commit()
            blocked = registry.validate_promotion_waivers(
                db, at="2026-09-11T12:00:00Z"
            )
            self.assertFalse(blocked["ok"])

            waiver = registry.add_waiver(
                db, rule_id="row-change", owner="release-owner", reason="reviewed",
                scope={"validation_id": validation_id, "evidence_sha256": "a" * 64},
                created_at="2026-09-11T11:30:00Z",
                expires_at="2026-09-12T11:30:00Z",
            )
            allowed = registry.validate_promotion_waivers(
                db, at="2026-09-11T12:00:00Z"
            )
            self.assertTrue(allowed["ok"], allowed["errors"])
            self.assertEqual(allowed["used_waiver_ids"], [waiver["waiver_id"]])

            with sqlite3.connect(db) as conn:
                conn.execute(
                    "UPDATE correction_waivers SET status='revoked' WHERE waiver_id=?",
                    (waiver["waiver_id"],),
                )
                conn.commit()
            revoked = registry.validate_promotion_waivers(
                db, at="2026-09-11T12:00:00Z"
            )
            self.assertFalse(revoked["ok"])

            with sqlite3.connect(db) as conn:
                conn.execute(
                    "UPDATE correction_waivers SET status='active',expires_at='2026-09-11T11:45:00Z' WHERE waiver_id=?",
                    (waiver["waiver_id"],),
                )
                conn.commit()
            expired = registry.validate_promotion_waivers(
                db, at="2026-09-11T12:00:00Z"
            )
            self.assertFalse(expired["ok"])
            with sqlite3.connect(db) as conn:
                conn.execute(
                    "UPDATE correction_waivers SET expires_at=?,scope_json='{}' WHERE waiver_id=?",
                    ("2026-09-12T11:30:00Z", waiver["waiver_id"]),
                )
                conn.commit()
            malformed = registry.validate_promotion_waivers(
                db, at="2026-09-11T12:00:00Z"
            )
            self.assertFalse(malformed["ok"])
            with sqlite3.connect(db) as conn:
                conn.execute(
                    "UPDATE correction_waivers SET scope_json=? WHERE waiver_id=?",
                    (json.dumps({"validation_id": "wrong", "evidence_sha256": "a" * 64}),
                     waiver["waiver_id"]),
                )
                conn.commit()
            unused = registry.validate_promotion_waivers(
                db, at="2026-09-11T12:00:00Z"
            )
            self.assertFalse(unused["ok"])

    def test_promotion_waiver_chronology_and_scope_matrix(self) -> None:
        instant = "2026-09-11T12:00:00Z"
        exact_scope = {
            "validation_id": "release-validation",
            "evidence_sha256": "a" * 64,
        }

        def evaluate(
            *,
            created_at: str = "2026-09-11T11:30:00Z",
            expires_at: str = "2026-09-12T11:30:00Z",
            status: str = "active",
            scope: dict[str, str] | None = None,
            duplicate: bool = False,
        ) -> dict[str, object]:
            with tempfile.TemporaryDirectory() as directory:
                db = Path(directory) / "registry.sqlite"
                registry.build_registry(db, observed_at=instant)
                with sqlite3.connect(db) as conn:
                    conn.execute(
                        "INSERT INTO correction_validations VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            "release-validation", None, "row-change", "v1", "high",
                            "failed", "{}", "{}", "a" * 64,
                            "2026-09-11T11:00:00Z", "", "test",
                        ),
                    )
                    conn.commit()
                waiver = registry.add_waiver(
                    db,
                    rule_id="row-change",
                    owner="release-owner",
                    reason="reviewed",
                    scope=exact_scope,
                    created_at="2026-09-11T11:30:00Z",
                    expires_at="2026-09-12T11:30:00Z",
                )
                with sqlite3.connect(db) as conn:
                    conn.execute(
                        """UPDATE correction_waivers
                           SET created_at=?,expires_at=?,status=?,scope_json=?
                           WHERE waiver_id=?""",
                        (
                            created_at,
                            expires_at,
                            status,
                            json.dumps(exact_scope if scope is None else scope),
                            waiver["waiver_id"],
                        ),
                    )
                    conn.commit()
                if duplicate:
                    registry.add_waiver(
                        db,
                        rule_id="row-change",
                        owner="second-release-owner",
                        reason="independent duplicate",
                        scope=exact_scope,
                        created_at="2026-09-11T11:45:00Z",
                        expires_at="2026-09-12T11:45:00Z",
                    )
                return registry.validate_promotion_waivers(db, at=instant)

        valid_cases = {
            "already active": {},
            "created exactly at validation instant": {"created_at": instant},
        }
        for label, kwargs in valid_cases.items():
            with self.subTest(label=label):
                result = evaluate(**kwargs)
                self.assertTrue(result["ok"], result["errors"])
                self.assertEqual(len(result["used_waiver_ids"]), 1)

        invalid_cases = {
            "future created": {
                "created_at": "2026-09-11T12:00:00.000001Z",
                "expires_at": "2026-09-12T12:00:00Z",
                "error": "not active yet",
            },
            "expiry equals instant": {"expires_at": instant, "error": "expired"},
            "past expiry": {
                "expires_at": "2026-09-11T11:59:59Z",
                "error": "expired",
            },
            "reversed chronology": {
                "created_at": "2026-09-11T11:30:00Z",
                "expires_at": "2026-09-11T11:00:00Z",
                "error": "expiry must be after creation",
            },
            "malformed creation": {"created_at": "not-a-time", "error": "malformed"},
            "malformed expiry": {"expires_at": "not-a-time", "error": "malformed"},
            "missing expiry": {"expires_at": "", "error": "malformed"},
            "revoked": {"status": "revoked", "error": "no active exact waiver"},
            "empty scope": {"scope": {}, "error": "malformed"},
            "wrong validation scope": {
                "scope": {"validation_id": "wrong", "evidence_sha256": "a" * 64},
                "error": "unused",
            },
            "wrong evidence scope": {
                "scope": {"validation_id": "release-validation", "evidence_sha256": "b" * 64},
                "error": "unused",
            },
            "duplicate exact scope": {"duplicate": True, "error": "duplicate"},
        }
        for label, settings in invalid_cases.items():
            with self.subTest(label=label):
                kwargs = dict(settings)
                expected_error = str(kwargs.pop("error"))
                result = evaluate(**kwargs)
                self.assertFalse(result["ok"])
                self.assertTrue(
                    any(expected_error in error for error in result["errors"]),
                    result["errors"],
                )

    def test_declarative_semantic_explanation_stays_consumed_across_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = root / "registry.sqlite"
            declarations = root / "explanations.json"
            declarations.write_text(json.dumps({
                "schema_version": 1,
                "explanations": [{
                    "artifact": "public_non_dicom",
                    "entity_table": "public_non_dicom_assets",
                    "primary_key": [["asset_id", "asset-1"]],
                    "change_kind": "modified",
                    "before_sha256": "a" * 64,
                    "after_sha256": "b" * 64,
                    "reviewer": "release-reviewer",
                    "approved_at": "2026-09-11T11:00:00Z",
                    "rationale": "Reviewed exact before and after rows.",
                }],
            }))
            registry.build_registry(
                db, observed_at="2026-09-11T12:00:00Z",
                semantic_explanations=declarations,
            )
            with sqlite3.connect(db) as conn:
                effect_id = conn.execute(
                    "SELECT effect_id FROM correction_effects WHERE effect_status='approved'"
                ).fetchone()[0]
            report = root / "report.json"
            report.write_text(json.dumps({
                "report_sha256": "c" * 64,
                "unexplained_high_severity": [],
                "semantic_explanations": {
                    "consumed_effect_ids": [effect_id],
                    "duplicate_matches": [], "malformed_effects": [],
                    "unused_effect_ids": [],
                },
            }))
            consumed = registry.consume_semantic_explanations(db, report)
            self.assertEqual(consumed["consumed"], 1)
            registry.build_registry(
                db, observed_at="2026-09-11T13:00:00Z", replace=True,
                semantic_explanations=declarations,
            )
            with sqlite3.connect(db) as conn:
                self.assertEqual(
                    conn.execute(
                        "SELECT effect_status,build_fingerprint FROM correction_effects WHERE effect_id=?",
                        (effect_id,),
                    ).fetchone(),
                    ("consumed", "c" * 64),
                )

    def base_record(self) -> dict[str, object]:
        scope = {
            "dataset_type": "Collection",
            "short_title": "TEST",
            "decision_type": "clinical_normalization",
            "target": "field:value",
        }
        record: dict[str, object] = {
            "case_id": registry.stable_id("case", scope),
            "status": "approved",
            "reviewer": "reviewer",
            "approver": "",
            "reviewed_at": "2026-09-11T00:00:00Z",
            "approved_at": "2026-09-11T00:00:00Z",
            "rationale": "Reviewed exact source mapping.",
            "resolution": {"value": "A"},
            "scope": scope,
            "negative_scope": {"must_not": ["overwrite_raw"]},
            "expected_effects": [{"field": "value_resolved"}],
            "evidence_observation_ids": [registry.stable_id("observation", "source")],
            "supersedes_revision_id": None,
            "stale_status": "current",
            "source_kind": "clinical_normalization",
            "policy_version": "v1",
        }
        record["decision_id"] = registry.decision_identity(
            str(record["source_kind"]), scope
        )
        record["revision_id"] = registry.revision_identity(record)
        return record

    def test_revision_changes_for_every_reviewed_semantic_dimension(self) -> None:
        base = self.base_record()
        original = base["revision_id"]
        mutations = {
            "status": "rejected",
            "reviewer": "second-reviewer",
            "rationale": "Different rationale.",
            "resolution": {"value": "B"},
            "scope": {**base["scope"], "target": "other"},
            "negative_scope": {"must_not": ["apply_elsewhere"]},
            "expected_effects": [{"field": "other"}],
            "evidence_observation_ids": [registry.stable_id("observation", "other")],
            "stale_status": "stale_source_changed",
        }
        for field, value in mutations.items():
            with self.subTest(field=field):
                changed = dict(base)
                changed[field] = value
                self.assertNotEqual(registry.revision_identity(changed), original)

    def test_decision_id_is_logical_while_scope_changes_identity(self) -> None:
        record = self.base_record()
        changed = dict(record)
        changed["rationale"] = "New rationale"
        self.assertEqual(
            registry.decision_identity(str(record["source_kind"]), record["scope"]),
            registry.decision_identity(str(changed["source_kind"]), changed["scope"]),
        )
        changed_scope = {**record["scope"], "target": "different"}
        self.assertNotEqual(
            registry.decision_identity(str(record["source_kind"]), record["scope"]),
            registry.decision_identity(str(record["source_kind"]), changed_scope),
        )

    def test_schema_rejects_invalid_or_tampered_record(self) -> None:
        record = self.base_record()
        self.assertEqual(registry.validate_decision_record(record), [])
        record["resolution"] = {"value": "tampered"}
        self.assertIn(
            "revision_id does not match revision content",
            registry.validate_decision_record(record),
        )


class RegistryBuildTests(unittest.TestCase):
    def test_stage_prior_registry_upgrades_schema1_before_release_link_and_build(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prior = root / "prior.sqlite"
            staged = root / "staged.sqlite"
            registry.build_registry(prior, observed_at="2026-10-13T21:03:53Z")
            with sqlite3.connect(prior) as conn:
                observation_count = int(conn.execute(
                    "SELECT COUNT(*) FROM correction_observations"
                ).fetchone()[0])
                prior_decision_digest = registry.decision_set_digest(conn)
                conn.execute("DROP TABLE correction_observation_versions")
                conn.execute(
                    "UPDATE registry_meta SET value='1' WHERE key='schema_version'"
                )
                conn.commit()

            strict_prior = registry.validate_database(prior)
            self.assertFalse(strict_prior["ok"])
            self.assertIn(
                "missing registry objects: correction_observation_versions",
                strict_prior["errors"],
            )
            staged_result = registry.stage_prior_registry(prior, staged)
            self.assertTrue(staged_result["ok"], staged_result["errors"])
            self.assertEqual(staged_result["prior_schema_version"], 1)
            self.assertEqual(staged_result["schema_version"], registry.SCHEMA_VERSION)
            self.assertEqual(
                staged_result["counts"]["correction_observation_versions"],
                observation_count,
            )
            self.assertEqual(
                staged_result["active_decision_set_sha256"], prior_decision_digest
            )

            linked = registry.link_release(
                staged,
                release_fingerprint="a" * 64,
                release_tag="tcia-metadata-v2-2026.10.13-test",
                source_health="verified_current",
                observed_at="2026-10-13T21:03:53Z",
            )
            self.assertTrue(linked["ok"], linked["errors"])
            refreshed = registry.build_registry(
                staged, observed_at="2026-10-14T15:53:40Z", replace=True
            )
            self.assertTrue(refreshed["ok"], refreshed["errors"])
            with sqlite3.connect(staged) as conn:
                self.assertEqual(
                    conn.execute(
                        "SELECT decision_set_sha256 FROM correction_releases "
                        "WHERE release_fingerprint=?",
                        ("a" * 64,),
                    ).fetchone()[0],
                    prior_decision_digest,
                )
                self.assertEqual(
                    conn.execute(
                        "SELECT COUNT(*) FROM correction_observations o "
                        "LEFT JOIN correction_observation_versions v "
                        "USING(observation_id) WHERE v.observation_id IS NULL"
                    ).fetchone()[0],
                    0,
                )
            restaged = root / "restaged.sqlite"
            restaged_result = registry.stage_prior_registry(staged, restaged)
            self.assertTrue(restaged_result["ok"], restaged_result["errors"])
            self.assertEqual(
                restaged_result["prior_schema_version"], registry.SCHEMA_VERSION
            )
            self.assertEqual(
                restaged_result["counts"]["correction_observation_versions"],
                refreshed["counts"]["correction_observation_versions"],
            )

    def test_observation_identity_is_stable_across_unrelated_record_versions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "registry.sqlite"
            with registry.create_database(path) as conn:
                common = {
                    "source_system": "tcia_wordpress",
                    "dataset_type": "Collection",
                    "short_title": "DEMO",
                    "source_record_type": "dataset",
                    "source_record_id": "17",
                    "source_url": "https://example.test/demo",
                    "source_field": "raw_json/usage_notes",
                    "excerpt": "Folder name is the Patient ID.",
                    "source_updated_at": "2026-10-14",
                    "detector": "wordpress_field_clue",
                    "detector_version": registry.DETECTOR_VERSION,
                    "clue_class": "identifier_naming",
                    "machine_confidence": "candidate",
                    "payload": {"proposal_only": True},
                }
                first = registry.insert_observation(
                    conn, **common, raw_record_sha256="a" * 64,
                    observed_at="2026-10-14T10:00:00Z",
                )
                registry.upsert_machine_case_and_proposal(
                    conn, observation_id=first, dataset_type="Collection",
                    short_title="DEMO", clue_class="identifier_naming",
                    observed_at="2026-10-14T10:00:00Z",
                )
                second = registry.insert_observation(
                    conn, **common, raw_record_sha256="b" * 64,
                    observed_at="2026-10-14T11:00:00Z",
                )
                registry.upsert_machine_case_and_proposal(
                    conn, observation_id=second, dataset_type="Collection",
                    short_title="DEMO", clue_class="identifier_naming",
                    observed_at="2026-10-14T11:00:00Z",
                )
                self.assertEqual(first, second)
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM correction_observations").fetchone()[0],
                    1,
                )
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM correction_proposals").fetchone()[0],
                    1,
                )
                self.assertEqual(
                    conn.execute(
                        "SELECT COUNT(*) FROM correction_observation_versions"
                    ).fetchone()[0],
                    2,
                )
                distinct_clue = registry.insert_observation(
                    conn, **{**common, "clue_class": "patient_mapping"},
                    raw_record_sha256="b" * 64,
                    observed_at="2026-10-14T11:00:00Z",
                )
                self.assertNotEqual(first, distinct_clue)
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM correction_observations").fetchone()[0],
                    2,
                )

    def test_schema1_observation_id_is_reused_and_backfilled(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prior = root / "prior.sqlite"
            staged = root / "staged.sqlite"
            legacy_id = registry.stable_id(
                "observation", "tcia_wordpress", "dataset", "17",
                "raw_json/usage_notes", "legacy-excerpt", "a" * 64,
                registry.DETECTOR_VERSION,
            )
            with registry.create_database(prior) as conn:
                excerpt = "Folder name is the Patient ID."
                excerpt_sha = registry.digest(excerpt.encode("utf-8"))
                conn.execute(
                    "INSERT INTO correction_observations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (legacy_id, "tcia_wordpress", "Collection", "DEMO", "dataset",
                     "17", "https://example.test/demo", "raw_json/usage_notes",
                     excerpt, excerpt_sha, "a" * 64, "2026-10-13",
                     "2026-10-13T10:00:00Z", "wordpress_field_clue",
                     registry.DETECTOR_VERSION, "identifier_naming", "candidate",
                     registry.canonical_json({"proposal_only": True})),
                )
                conn.execute("DROP TABLE correction_observation_versions")
                conn.commit()
            with registry.create_database(staged) as conn:
                registry.copy_prior_registry(conn, prior)
                reused = registry.insert_observation(
                    conn, source_system="tcia_wordpress",
                    dataset_type="Collection", short_title="DEMO",
                    source_record_type="dataset", source_record_id="17",
                    source_url="https://example.test/demo",
                    source_field="raw_json/usage_notes", excerpt=excerpt,
                    raw_record_sha256="b" * 64,
                    source_updated_at="2026-10-14",
                    observed_at="2026-10-14T10:00:00Z",
                    detector="wordpress_field_clue",
                    detector_version=registry.DETECTOR_VERSION,
                    clue_class="identifier_naming", machine_confidence="candidate",
                    payload={"proposal_only": True},
                )
                self.assertEqual(reused, legacy_id)
                versions = conn.execute(
                    "SELECT raw_record_sha256 FROM correction_observation_versions "
                    "ORDER BY raw_record_sha256"
                ).fetchall()
                self.assertEqual(
                    [tuple(row) for row in versions],
                    [("a" * 64,), ("b" * 64,)],
                )

    def test_staged_refresh_preserves_history_and_failed_build_preserves_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            out = root / "registry.sqlite"
            registry.build_registry(out, observed_at="2026-09-11T12:00:00Z")
            registry.link_release(
                out, release_fingerprint="f" * 64, release_tag="release-1",
                source_health="verified_current", observed_at="2026-09-11T12:10:00Z",
                change_report_sha256="a" * 64,
            )
            waiver = registry.add_waiver(
                out, rule_id="bounded", owner="curator", reason="test",
                scope={"dataset": "TEST"}, created_at="2026-09-11T12:15:00Z",
                expires_at="2026-09-12T12:15:00Z",
            )
            with sqlite3.connect(out) as conn:
                original_revision = conn.execute(
                    "SELECT revision_id FROM agent_active_corrections ORDER BY revision_id LIMIT 1"
                ).fetchone()[0]
            stale = registry.mark_revision_stale(
                out, original_revision, stale_status="stale_source_changed",
                executed_at="2026-09-11T12:20:00Z",
            )
            self.assertTrue(stale["ok"])
            with sqlite3.connect(out) as conn:
                before = {
                    table: {row[0] for row in conn.execute(f"SELECT {column} FROM {table}")}
                    for table, column in (
                        ("correction_observations", "observation_id"),
                        ("correction_decisions", "revision_id"),
                        ("correction_effects", "effect_id"),
                        ("correction_validations", "validation_id"),
                        ("correction_releases", "release_fingerprint"),
                        ("correction_release_revisions", "release_fingerprint || ':' || revision_id"),
                        ("correction_waivers", "waiver_id"),
                    )
                }
                pointers = dict(conn.execute(
                    "SELECT case_id,current_revision_id FROM correction_cases"
                ))
            refreshed = registry.build_registry(
                out, observed_at="2026-09-11T13:00:00Z", replace=True
            )
            self.assertTrue(refreshed["ok"], refreshed["errors"])
            with sqlite3.connect(out) as conn:
                for table, ids in before.items():
                    column = {
                        "correction_observations": "observation_id",
                        "correction_decisions": "revision_id",
                        "correction_effects": "effect_id",
                        "correction_validations": "validation_id",
                        "correction_releases": "release_fingerprint",
                        "correction_release_revisions": "release_fingerprint || ':' || revision_id",
                        "correction_waivers": "waiver_id",
                    }[table]
                    self.assertTrue(ids.issubset({row[0] for row in conn.execute(f"SELECT {column} FROM {table}")}))
                self.assertEqual(
                    {case: revision for case, revision in conn.execute(
                        "SELECT case_id,current_revision_id FROM correction_cases"
                    ) if case in pointers},
                    pointers,
                )
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM correction_waivers WHERE waiver_id=?", (waiver["waiver_id"],)).fetchone()[0], 1
                )
            prior_bytes = out.read_bytes()
            with self.assertRaises(FileNotFoundError):
                registry.build_registry(
                    out, clinical_module=root / "missing.py",
                    observed_at="2026-09-11T14:00:00Z", replace=True,
                )
            self.assertEqual(out.read_bytes(), prior_bytes)

    def test_reviewed_revision_supersedes_without_deleting_history(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "registry.sqlite"
            with registry.create_database(path) as conn:
                kwargs = {
                    "source_kind": "clinical_normalization",
                    "dataset_type": "Collection",
                    "short_title": "TEST",
                    "decision_type": "display_mapping",
                    "target": "raw:A",
                    "status": "approved",
                    "reviewer": "curator",
                    "reviewed_at": "2026-09-10T00:00:00Z",
                    "rationale": "Initial reviewed mapping.",
                    "resolution": {"value": "A"},
                    "expected_effects": [{
                        "artifact": "clinical", "entity_table": "clinical_facts",
                        "field_name": "value_resolved", "effect_kind": "resolve",
                        "after": "A",
                    }],
                    "evidence": [{"source_record_id": "source", "excerpt": "A means A."}],
                }
                first = registry.make_reviewed_decision(conn, **kwargs)
                second = registry.make_reviewed_decision(
                    conn, **{
                        **kwargs,
                        "reviewed_at": "2026-09-11T00:00:00Z",
                        "rationale": "Updated reviewed mapping.",
                        "resolution": {"value": "Alpha"},
                        "evidence": [{"source_record_id": "source-v2", "excerpt": "A means Alpha."}],
                        "supersedes_revision_id": first,
                    }
                )
                conn.commit()
                self.assertNotEqual(first, second)
                self.assertEqual(
                    conn.execute(
                        "SELECT status FROM correction_decisions WHERE revision_id=?", (first,)
                    ).fetchone()[0],
                    "approved",
                )
                self.assertEqual(
                    conn.execute(
                        "SELECT current_revision_id FROM correction_cases"
                    ).fetchone()[0],
                    second,
                )
                self.assertEqual(
                    conn.execute(
                        "SELECT supersedes_revision_id FROM correction_decisions WHERE revision_id=?",
                        (second,),
                    ).fetchone()[0],
                    first,
                )

    def test_wordpress_clues_are_field_level_and_proposal_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            snapshot = root / "snapshot.sqlite"
            out = root / "registry.sqlite"
            conn = sqlite3.connect(snapshot)
            conn.executescript(
                """
                CREATE TABLE agent_datasets (
                    dataset_type TEXT, short_title TEXT, id TEXT, link TEXT,
                    date_updated TEXT, hidden INTEGER, summary TEXT, abstract TEXT,
                    detailed_description TEXT, source_collections TEXT, raw_json TEXT
                );
                CREATE TABLE agent_current_downloads (
                    dataset_type TEXT, short_title TEXT, download_id TEXT,
                    download_url TEXT, date_updated TEXT, description TEXT,
                    download_title TEXT, subjects TEXT, studies TEXT, series TEXT,
                    images TEXT, license_label TEXT, requirements_text TEXT,
                    raw_json TEXT
                );
                """
            )
            raw = json.dumps({
                "usage_notes": "Folder name is the Patient ID.",
                "geometry_note": "Volumes contain 3D voxel spacing.",
            }, separators=(",", ":"))
            conn.execute(
                "INSERT INTO agent_datasets VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                ("Analysis Result", "AR", "17", "https://example.test/ar",
                 "2026-09-10", 0, "A subset of SOURCE with 12 patients.", "",
                 "No patient-level mapping is published.", "SOURCE", raw),
            )
            conn.execute(
                "INSERT INTO agent_datasets VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                ("Collection", "HIDDEN", "18", "https://example.test/hidden",
                 "2026-09-10", 1, "Patient ID is in the folder.", "", "", "", raw),
            )
            conn.execute(
                "INSERT INTO agent_current_downloads VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("Analysis Result", "AR", "99", "https://example.test/file",
                 "2026-09-10", "Controlled access; 12 image files.",
                 "Patient files", "12", "", "", "12", "Restricted", "Authorization required", raw),
            )
            conn.commit()
            original_raw = conn.execute("SELECT raw_json FROM agent_datasets").fetchone()[0]
            conn.close()

            result = registry.build_registry(
                out, snapshot=snapshot,
                curation=root / "missing-curation.json",
                source_links=root / "missing-links.csv",
                clinical_module=ROOT / "scripts/tcia_clinical_metadata.py",
                observed_at="2026-09-11T12:00:00Z", replace=True,
            )
            self.assertTrue(result["ok"], result["errors"])
            with sqlite3.connect(out) as built:
                clue_classes = {
                    row[0] for row in built.execute(
                        "SELECT DISTINCT clue_class FROM correction_observations WHERE detector='wordpress_field_clue'"
                    )
                }
                self.assertTrue(
                    {"identifier_naming", "source_relationship", "count_statement",
                     "access_constraint", "geometry", "unavailability"}.issubset(clue_classes)
                )
                self.assertEqual(
                    built.execute("SELECT MIN(proposal_only) FROM correction_proposals").fetchone()[0], 1
                )
                self.assertEqual(
                    built.execute(
                        "SELECT COUNT(*) FROM correction_decisions d JOIN correction_observations o "
                        "ON instr(d.evidence_observation_ids_json,o.observation_id)>0 "
                        "WHERE o.detector='wordpress_field_clue' AND d.status='approved'"
                    ).fetchone()[0], 0
                )
                self.assertEqual(
                    built.execute(
                        "SELECT COUNT(*) FROM correction_observations WHERE short_title='HIDDEN'"
                    ).fetchone()[0],
                    0,
                )
            with sqlite3.connect(snapshot) as source:
                self.assertEqual(source.execute("SELECT raw_json FROM agent_datasets").fetchone()[0], original_raw)

    def test_real_migrations_cover_public_source_links_and_clinical_policy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "registry.sqlite"
            result = registry.build_registry(out, observed_at="2026-09-11T12:00:00Z")
            self.assertTrue(result["ok"], result["errors"])
            with sqlite3.connect(out) as conn:
                kinds = dict(conn.execute(
                    "SELECT source_kind,COUNT(*) FROM correction_decisions GROUP BY source_kind"
                ))
                self.assertGreater(kinds.get("public_non_dicom_crosswalk", 0), 0)
                self.assertGreater(kinds.get("analysis_result_source_link", 0), 0)
                self.assertGreater(kinds.get("clinical_normalization", 0), 100)
                constants = {
                    json.loads(row[0]).get("clinical_policy_constant")
                    for row in conn.execute(
                        "SELECT scope_json FROM correction_decisions WHERE source_kind='clinical_normalization'"
                    )
                }
                self.assertEqual(constants, set(registry.CLINICAL_DECISION_CONSTANTS))
                self.assertGreater(
                    conn.execute("SELECT COUNT(*) FROM agent_active_corrections").fetchone()[0], 100
                )
                self.assertGreater(
                    conn.execute("SELECT COUNT(*) FROM agent_field_resolution_trace").fetchone()[0], 100
                )
                self.assertGreater(
                    conn.execute("SELECT COUNT(*) FROM correction_assertions").fetchone()[0], 0
                )
                migration_counts = json.loads(dict(conn.execute(
                    "SELECT key,value FROM registry_meta"
                ))["migration_counts"])
                self.assertGreater(migration_counts["declarative_assertions"], 0)

    def test_schema_document_is_valid_json_and_requires_review_fields(self) -> None:
        schema = json.loads(
            (ROOT / "references/correction-registry-v1.schema.json").read_text()
        )
        self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        self.assertTrue(
            {"reviewer", "reviewed_at", "negative_scope", "expected_effects",
             "evidence_observation_ids", "stale_status"}.issubset(schema["required"])
        )

    def test_snapshot_source_health_preserves_fallback_detail(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "snapshot-manifest.json"
            manifest.write_text(json.dumps({
                "generated_at_utc": "2026-09-11T12:00:00Z",
                "source_status": {
                    "wordpress_collections": "live",
                    "wordpress_analysis_results": "fallback_snapshot",
                },
                "warnings": [{"source": "wordpress_analysis_results", "rows": 29}],
            }))
            health = registry.snapshot_source_health(manifest)
            self.assertEqual(health["status"], "degraded")
            self.assertEqual(
                health["sources"]["wordpress_analysis_results"], "fallback_snapshot"
            )
            self.assertEqual(len(health["manifest_sha256"]), 64)

    def test_release_link_waiver_and_staleness_are_queryable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "registry.sqlite"
            registry.build_registry(out, observed_at="2026-09-11T12:00:00Z")
            linked = registry.link_release(
                out, release_fingerprint="f" * 64,
                release_tag="test-release", source_health="verified_current",
                observed_at="2026-09-11T12:30:00Z",
                change_report_sha256="a" * 64,
            )
            self.assertTrue(linked["ok"], linked["errors"])
            waiver = registry.add_waiver(
                out, rule_id="temporary-source-health", owner="curator",
                reason="Bounded review exception", scope={"source": "wordpress"},
                created_at="2026-09-11T12:30:00Z",
                expires_at="2026-09-12T12:30:00Z",
            )
            self.assertTrue(waiver["ok"], waiver["errors"])
            with sqlite3.connect(out) as conn:
                revision_id = conn.execute(
                    "SELECT revision_id FROM agent_active_corrections "
                    "WHERE source_kind!='semantic_change_explanation' "
                    "ORDER BY revision_id LIMIT 1"
                ).fetchone()[0]
                health = conn.execute(
                    "SELECT source_health,change_report_sha256 FROM agent_release_evidence_health"
                ).fetchone()
                self.assertEqual(health, ("verified_current", "a" * 64))
            stale = registry.mark_revision_stale(
                out, revision_id, stale_status="stale_source_changed",
                executed_at="2026-09-11T13:00:00Z",
            )
            self.assertTrue(stale["ok"], stale["errors"])
            with sqlite3.connect(out) as conn:
                self.assertEqual(
                    conn.execute(
                        "SELECT status,stale_status FROM correction_decisions WHERE revision_id=?",
                        (revision_id,),
                    ).fetchone(),
                    ("approved", "current"),
                )
                current = conn.execute(
                    "SELECT current_revision_id FROM correction_cases "
                    "WHERE current_revision_id<>? AND stale_status='stale_source_changed' LIMIT 1",
                    (revision_id,),
                ).fetchone()[0]
                self.assertEqual(
                    conn.execute(
                        "SELECT status,stale_status,supersedes_revision_id "
                        "FROM correction_decisions WHERE revision_id=?",
                        (current,),
                    ).fetchone(),
                    ("stale", "stale_source_changed", revision_id),
                )
                self.assertEqual(
                    conn.execute(
                        "SELECT COUNT(*) FROM agent_correction_queue WHERE current_revision_id=?",
                        (current,),
                    ).fetchone()[0],
                    1,
                )
                self.assertEqual(
                    conn.execute(
                        "SELECT change_kind,current_revision_id "
                        "FROM agent_correction_changes_since_release "
                        "WHERE released_revision_id=?",
                        (revision_id,),
                    ).fetchone(),
                    ("stale", current),
                )
                self.assertEqual(
                    conn.execute(
                        "SELECT stale_revision_count FROM agent_release_evidence_health"
                    ).fetchone()[0],
                    1,
                )

    def test_release_identity_is_immutable_and_exact_relink_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "registry.sqlite"
            registry.build_registry(out, observed_at="2026-09-11T12:00:00Z")
            base = dict(
                release_fingerprint="e" * 64, release_tag="release-1",
                source_health="verified_current", change_report_sha256="b" * 64,
            )
            registry.link_release(out, observed_at="2026-09-11T12:30:00Z", **base)
            with sqlite3.connect(out) as conn:
                before = (
                    conn.execute("SELECT * FROM correction_releases").fetchall(),
                    conn.execute("SELECT * FROM correction_release_revisions ORDER BY 1,2").fetchall(),
                )
            registry.link_release(out, observed_at="2026-09-11T13:30:00Z", **base)
            with sqlite3.connect(out) as conn:
                self.assertEqual(conn.execute("SELECT * FROM correction_releases").fetchall(), before[0])
                self.assertEqual(conn.execute("SELECT * FROM correction_release_revisions ORDER BY 1,2").fetchall(), before[1])
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM agent_release_evidence_health").fetchone()[0], 1)
            for changed in (
                {"release_tag": "release-2"},
                {"source_health": "degraded"},
                {"change_report_sha256": "c" * 64},
            ):
                with self.subTest(changed=changed), self.assertRaises(ValueError):
                    registry.link_release(
                        out, observed_at="2026-09-11T14:00:00Z", **{**base, **changed}
                    )
            with sqlite3.connect(out) as conn:
                # A changed active membership for the same fingerprint must fail;
                # use the public helper to append the additional reviewed decision.
                registry.make_reviewed_decision(
                    conn, source_kind="clinical_normalization", dataset_type="Collection",
                    short_title="EXTRA", decision_type="display_mapping", target="raw:X",
                    status="approved", reviewer="curator",
                    reviewed_at="2026-09-11T13:45:00Z", rationale="Reviewed extra mapping.",
                    resolution={"value": "X"},
                    expected_effects=[{
                        "artifact": "clinical", "entity_table": "clinical_facts",
                        "field_name": "value_resolved", "effect_kind": "resolve", "after": "X",
                    }],
                    evidence=[{"source_record_id": "extra-source", "excerpt": "X means X."}],
                )
                conn.commit()
            with self.assertRaises(ValueError):
                registry.link_release(out, observed_at="2026-09-11T14:00:00Z", **base)
            with sqlite3.connect(out) as conn:
                self.assertEqual(conn.execute("SELECT * FROM correction_releases").fetchall(), before[0])
                self.assertEqual(conn.execute("SELECT * FROM correction_release_revisions ORDER BY 1,2").fetchall(), before[1])

    def test_clinical_policy_inventory_independently_covers_production_families(self) -> None:
        expected_families = {
            "concept_code_normalization", "canonical_display_normalization",
            "nlst_morphology_decode", "nlst_topography_decode", "nlst_screening_decode",
            "dataset_value_decode", "source_column_concept_override",
            "source_column_unit_override", "screening_diagnosis_resolution",
            "permanent_screening_review", "subject_column_override",
            "reviewed_cohort_pattern", "hungarian_colorectal_decode",
            "ct_colonography_workbook_decode", "ct_colonography_patient_histology",
            "ea1141_workbook_decode", "ea1141_patient_diagnosis",
            "hnscc_workbook_decode", "hnscc_official_cohort_promotion",
            "official_source_transform_versioning",
        }
        self.assertEqual(set(registry.CLINICAL_POLICY_INVENTORY), expected_families)
        classifications = {value[0] for value in registry.CLINICAL_POLICY_INVENTORY.values()}
        self.assertEqual(classifications, {"registry_covered", "procedural_with_evidence"})
        inventory_constants = {
            constant for _, constants in registry.CLINICAL_POLICY_INVENTORY.values()
            for constant in constants
        }
        self.assertEqual(inventory_constants, set(registry.CLINICAL_DECISION_CONSTANTS))
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "registry.sqlite"
            registry.build_registry(out, observed_at="2026-09-11T12:00:00Z")
            with sqlite3.connect(out) as conn:
                for constant, expected_field in (
                    ("CT_COLONOGRAPHY_HISTOLOGY", "lesion_histology/primary_diagnosis"),
                    ("CT_COLONOGRAPHY_NONMALIGNANT_SEVERITY", "primary_diagnosis"),
                    ("EA1141_RACE", "race"), ("EA1141_ETHNICITY", "ethnicity"),
                    ("EA1141_GRADE", "grade"),
                    ("EA1141_HANDLED_COLUMNS", "official_workbook_column_handling"),
                    ("HNSCC_HANDLED_COLUMNS", "official_workbook_column_handling"),
                    ("OFFICIAL_SOURCE_TRANSFORM_VERSIONS", "transform_version"),
                ):
                    rows = conn.execute(
                        """SELECT d.evidence_observation_ids_json,e.field_name
                           FROM correction_decisions d JOIN correction_effects e USING(revision_id)
                           WHERE json_extract(d.scope_json,'$.clinical_policy_constant')=?""",
                        (constant,),
                    ).fetchall()
                    self.assertTrue(rows, constant)
                    self.assertTrue(all(json.loads(row[0]) for row in rows), constant)
                    self.assertTrue(all(row[1] == expected_field for row in rows), constant)
                procedural = conn.execute(
                    """SELECT json_extract(d.scope_json,'$.transformation_family'),
                              d.evidence_observation_ids_json,e.field_name
                       FROM correction_decisions d JOIN correction_effects e USING(revision_id)
                       WHERE d.source_kind='clinical_derivation_policy'
                       ORDER BY 1"""
                ).fetchall()
                self.assertEqual(
                    {row[0] for row in procedural},
                    {"ct_colonography_patient_histology", "ea1141_patient_diagnosis",
                     "hnscc_official_cohort_promotion"},
                )
                self.assertTrue(all(json.loads(row[1]) and row[2] for row in procedural))


if __name__ == "__main__":
    unittest.main()
