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

    def add_treatment_history(self):
        import sqlite3

        old = sqlite3.connect(self.previous)
        old.row_factory = sqlite3.Row
        self.addCleanup(old.close)
        events = []
        for number, values in enumerate((
            {"treatment_type": "targeted drug therapy"},
            {"treatment_type": "RT + Chemo", "treatment_anatomic_site": "parietal lobe"},
            {"treatment_type": "non-targeted drug therapy", "therapeutic_agent": "Temozolomide"},
        ), 2):
            c.insert_row_and_facts(
                old, source_id="cda:cmbmel", source_kind="cda", short_title="CMB-MEL",
                subject_id="MSB-TEST", table_name="cda.treatment", row_number=number,
                row={"data_source": "CTDC", "subject_id": "cmb_mel.MSB-TEST", **values},
                facts=[(k, v, k, None) for k, v in values.items()],
            )
            fields = old.execute(
                "SELECT concept, fact_id, row_sha256, value_normalized FROM clinical_facts "
                "JOIN clinical_rows USING (source_row_id) WHERE row_number=?", (number,),
            ).fetchall()
            events.append(dict(
                subject="cmbmel:msb-test", ctdc_subject_id="cmb_mel.MSB-TEST",
                row_sha256=fields[0]["row_sha256"],
                fields={f["concept"]: dict(fact_id=f["fact_id"], value_normalized=f["value_normalized"])
                        for f in fields},
            ))
        old.commit()
        data = json.loads(review.REFERENCE.read_text())
        data["historical_treatments"] = events
        review.REFERENCE.write_text(json.dumps(data))

    def test_treatment_history_keeps_event_links_without_summary_fields(self):
        self.add_treatment_history()
        result, meta = self.resolve()
        self.assertEqual(meta["historical_treatment_rows"], 3)
        self.assertEqual(self.resolve(), (result, meta))
        c.materialize_clinical_qc(self.db)
        c.materialize_subjects(self.db, result)
        values = json.loads(self.db.execute("SELECT resolved_values_json FROM clinical_subjects").fetchone()[0])
        self.assertFalse({"treatment_type", "therapeutic_agent", "treatment_anatomic_site"} & values.keys())
        rows = self.db.execute(
            "SELECT r.row_json, count(*) FROM clinical_rows r JOIN clinical_facts USING(source_row_id) "
            "WHERE table_name='cda.treatment' GROUP BY r.source_row_id"
        )
        counts = {json.loads(row[0])["treatment_type"]: row[1] for row in rows}
        self.assertEqual(counts, {"targeted drug therapy": 1, "RT + Chemo": 2,
                                  "non-targeted drug therapy": 2})

    def test_missing_treatment_field_requires_review(self):
        self.add_treatment_history()
        data = json.loads(review.REFERENCE.read_text())
        del data["historical_treatments"][1]["fields"]["treatment_anatomic_site"]
        review.REFERENCE.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "Incomplete CTDC treatment"):
            self.resolve()

    def test_returning_treatment_blocks_history(self):
        self.add_treatment_history()
        self.add_observation(self.db, "treatment_type", "RT + Chemo")
        with self.assertRaisesRegex(ValueError, "Changed December CTDC treatment"):
            self.resolve()
