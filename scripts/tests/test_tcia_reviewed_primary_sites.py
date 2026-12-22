import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tcia_clinical_metadata as clinical


class PrimarySites(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "review.json"
        self.db = clinical.init_db(Path(":memory:"), replace=False)
        self.addCleanup(self.db.close)
        target = patch.object(clinical, "PRIMARY_SITE_REVIEW", self.path)
        target.start()
        self.addCleanup(target.stop)
        for title in ("CMB-A", "CMB-B"):
            clinical.insert_source(self.db, source_id=title, source_kind="cda",
                                   short_title=title, source_signature_value="fixture")
            for number, site in enumerate(("Blood", "Lung"), 1):
                clinical.insert_row_and_facts(
                    self.db, source_id=title, source_kind="cda", short_title=title,
                    subject_id="ONE", table_name="cda.observation", row_number=number,
                    row={"observed_anatomic_site": site},
                    facts=[("primary_site", site, "observed_anatomic_site", None)],
                )
        hashes = sorted(r[0] for r in self.db.execute(
            "SELECT row_sha256 FROM clinical_rows WHERE short_title='CMB-A'"))
        self.case = dict(dataset="CMB-A", subject_id="ONE", diagnosis_record_id="d",
                         primary_disease_site="Breast",
                         observation_digest=clinical.sha256_bytes("\n".join(hashes).encode()))
        self.save([self.case])

    def save(self, cases):
        self.path.write_text(json.dumps(dict(cda_release_fingerprint="reviewed", cases=cases)))

    def test_scope_replay_and_ordinals(self):
        self.assertIsNone(clinical.apply_reviewed_primary_sites(self.db, "other"))
        self.db.execute("UPDATE clinical_rows SET row_number=99-row_number")
        result = clinical.apply_reviewed_primary_sites(self.db, "reviewed")
        self.assertEqual(result["observed_facts_separated"], 2)
        self.assertEqual(clinical.apply_reviewed_primary_sites(
            self.db, "reviewed")["observed_facts_separated"], 0)
        clinical.materialize_subjects(self.db)
        subjects = dict(self.db.execute("SELECT short_title,resolved_values_json FROM clinical_subjects"))
        self.assertEqual(json.loads(subjects["CMB-A"]), {"primary_site": "Breast"})
        self.assertIn(json.loads(subjects["CMB-B"])["primary_site"], {"Blood", "Lung"})
        self.assertEqual(self.db.execute(
            "SELECT count(*) FROM clinical_facts WHERE concept='observed_anatomic_site'").fetchone()[0], 2)

    def test_changed_context(self):
        self.db.execute("UPDATE clinical_rows SET row_json='{}'")
        with self.assertRaisesRegex(ValueError, "Changed primary site"):
            clinical.apply_reviewed_primary_sites(self.db, "reviewed")

    def test_duplicate_and_conflicting_records(self):
        self.save([self.case, self.case])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            clinical.apply_reviewed_primary_sites(self.db, "reviewed")
        self.save([dict(self.case, gdc_primary_site="Liver")])
        with self.assertRaisesRegex(ValueError, "conflicting"):
            clinical.apply_reviewed_primary_sites(self.db, "reviewed")

    def test_new_authoritative_source(self):
        self.db.execute("UPDATE clinical_facts SET source_kind='idc_clinical', "
                        "original_column='primary_site',subject_key='cmba:one' WHERE short_title='CMB-B'")
        with self.assertRaisesRegex(ValueError, "Additional primary site"):
            clinical.apply_reviewed_primary_sites(self.db, "reviewed")

    def test_display_vote_survives_site_separation(self):
        self.db.execute("UPDATE clinical_facts SET value_text='blood', value_resolved='blood' "
                        "WHERE value_text='Blood' AND short_title='CMB-A'")
        self.db.execute("INSERT INTO clinical_dataset_inferences "
                        "(short_title,concept,source_field,inferred_value,eligible,eligibility_reason) "
                        "VALUES ('CMB-A','primary_site','site','Blood',1,'fixture')")
        clinical.harmonize_wordpress_display_spellings(self.db)
        before = clinical.canonical_display_map(self.db)
        clinical.apply_reviewed_primary_sites(self.db, "reviewed")
        clinical.materialize_clinical_qc(self.db)
        after = clinical.canonical_display_map(self.db)
        self.assertEqual(before["primary_site", "blood"], "Blood")
        self.assertEqual(after["primary_site", "blood"], "Blood")
        self.assertEqual(after["primary_site", "lung"], before["primary_site", "lung"])
