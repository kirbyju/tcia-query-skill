import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tcia_clinical_metadata as c
import tcia_cda_reviewed_resolutions as review


class MissingStatusTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.previous = root / "previous.sqlite"
        self.db = c.init_db(Path(":memory:"), replace=False)
        self.addCleanup(self.db.close)
        old = c.init_db(self.previous, replace=False)
        self.addCleanup(old.close)
        for db, date in ((old, "2026-09-24"), (self.db, "2026-12-16")):
            c.insert_source(db, source_id="cda:cmbmel", source_kind="cda", short_title="CMB-MEL",
                            source_signature_value=date, source_date=date)
        self.add_observation(old, "vital_status", "dead")
        old.commit()
        self.add_observation(self.db, "grade", "G2")
        fact = old.execute("SELECT fact_id, row_sha256, value_normalized FROM clinical_facts "
                           "JOIN clinical_rows USING (source_row_id)").fetchone()
        decision = dict(subject="cmbmel:msb-test", concept="vital_status", previous_value="Dead",
                        disposition="retain_missing_ctdc_status", historical_source_id="cda:cmbmel",
                        ctdc_subject_id="cmb_mel.MSB-TEST", retained_evidence=dict(fact))
        ref = root / "decisions.json"
        ref.write_text(json.dumps(dict(cda_release_fingerprint="dec", decisions=[decision],
                                       reviewed_source_report_digest="test")))
        reference = patch.object(review, "REFERENCE", ref)
        reference.start()
        self.addCleanup(reference.stop)

    def add_observation(self, db, concept, value):
        c.insert_row_and_facts(
            db, source_id="cda:cmbmel", source_kind="cda", short_title="CMB-MEL",
            subject_id="MSB-TEST", table_name="cda.observation", row_number=1,
            row={"data_source": "CTDC", "subject_id": "cmb_mel.MSB-TEST", concept: value},
            facts=[(concept, value, concept, None)],
        )

    def resolve(self, fingerprint="dec"):
        return review.reviewed_resolutions(self.db, self.previous, fingerprint, stable_id=c.stable_id)

    def test_historical_status_is_scoped_and_idempotent(self):
        self.assertEqual(self.resolve("next"), ({}, None))
        result, meta = self.resolve()
        self.assertEqual(meta["historical_observations"], 1)
        self.assertEqual(self.resolve(), (result, meta))
        c.materialize_subjects(self.db, result)
        row = self.db.execute("SELECT * FROM clinical_subjects").fetchone()
        self.assertEqual(row["vital_status"], "Dead")
        self.assertEqual(json.loads(row["resolved_sources_json"])["vital_status"]["source_kind"],
                         "cda_review_history")
        self.assertEqual(self.db.execute("SELECT count(*) FROM clinical_facts "
                                         "WHERE concept='vital_status'").fetchone()[0], 1)

    def test_restored_source_status_blocks_carry_forward(self):
        self.add_observation(self.db, "vital_status", "alive")
        with self.assertRaisesRegex(ValueError, "Changed December CTDC"):
            self.resolve()

    def test_changed_participant_link_blocks_carry_forward(self):
        self.db.execute("UPDATE clinical_rows SET row_json=replace(row_json,'MSB-TEST','MSB-OTHER')")
        with self.assertRaisesRegex(ValueError, "Changed December CTDC"):
            self.resolve()

    def test_missing_history_is_not_fabricated(self):
        self.previous = None
        with self.assertRaisesRegex(ValueError, "Missing reviewed CDA observation"):
            self.resolve()
