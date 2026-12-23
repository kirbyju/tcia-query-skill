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


class SarOutcomeTest(unittest.TestCase):
    def setUp(self):
        self.db = c.init_db(Path(":memory:"), replace=False)
        self.addCleanup(self.db.close)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ref = Path(tmp.name) / "manifest.json"
        reference = patch.object(review, "REFERENCE", self.ref)
        reference.start()
        self.addCleanup(reference.stop)
        self.record = dict(participant="C3L-TEST", project="CPTAC3", case_id="case",
                           demographic_id="demo", index_date="Diagnosis", vital_status="Dead",
                           days_to_death=726, last_follow_up=704, cause_of_death="Cancer Related")
        for kind in ("cda", "pdc_primary_site"):
            c.insert_source(self.db, source_id=kind, source_kind=kind, short_title="CPTAC-SAR",
                            source_signature_value="fixture")
        self.add("primary_site", "Soft tissues", "pdc_primary_site")
        self.add("vital_status", "Dead")

    def add(self, concept, value, kind="cda"):
        c.insert_row_and_facts(
            self.db, source_id=kind, source_kind=kind, short_title="CPTAC-SAR",
            subject_id="C3L-TEST", table_name="pdc.case" if kind != "cda" else "cda.observation",
            row_number=1, row={"case_id": "case", concept: value},
            facts=[(concept, value, concept, None)],
            fact_provenance={"cda_subject_id": "CPTAC3.C3L-TEST", "cda_data_source": "PDC"},
        )

    def apply(self, reviewed, fingerprint="dec"):
        self.ref.write_text(json.dumps(dict(cda_release_fingerprint="dec", sar_outcomes=[self.record])))
        return c.apply_reviewed_sar_outcomes(self.db, fingerprint, reviewed)

    def test_approved_fields_and_explicit_interval(self):
        self.add("cause_of_death", "Cancer-Related Death")
        reviewed = {}
        self.assertEqual(self.apply(reviewed, "other"), 0)
        self.assertFalse(reviewed)
        self.db.execute("UPDATE clinical_rows SET row_number=99")
        self.assertEqual(self.apply(reviewed), 1)
        self.assertEqual(len(reviewed), 2)
        c.materialize_subjects(self.db, reviewed)
        row = self.db.execute("SELECT * FROM clinical_subjects").fetchone()
        self.assertEqual((row["vital_status"], row["days_to_death"]), ("Dead", "726"))
        self.assertEqual(json.loads(row["resolved_values_json"])["cause_of_death"], "Cancer-Related Death")

    def test_missing_or_changed_cause_blocks_review(self):
        with self.assertRaisesRegex(ValueError, "Missing CDA outcome"):
            self.apply({})
        self.add("cause_of_death", "Infection")
        with self.assertRaisesRegex(ValueError, "Changed CDA outcome"):
            self.apply({})

    def test_invalid_timing_or_case_link_blocks_review(self):
        for field, value in (("index_date", None), ("last_follow_up", 800), ("case_id", "other")):
            with patch.dict(self.record, {field: value}), self.assertRaises(ValueError):
                self.apply({})

    def test_alive_has_no_cause_or_interval(self):
        self.db.execute("DELETE FROM clinical_facts WHERE concept='vital_status'")
        self.add("vital_status", "Alive")
        self.record.update(vital_status="Alive", cause_of_death="Not Reported", days_to_death=None)
        reviewed = {}
        self.assertEqual(self.apply(reviewed), 0)
        self.assertEqual(len(reviewed), 1)
        c.materialize_subjects(self.db, reviewed)
        row = self.db.execute("SELECT * FROM clinical_subjects").fetchone()
        self.assertEqual(row["vital_status"], "Alive")
        self.assertIsNone(row["days_to_death"])


class ReplacementReviewTest(unittest.TestCase):
    def setUp(self):
        self.db = c.init_db(Path(":memory:"), replace=False)
        self.addCleanup(self.db.close)
        c.insert_source(self.db, source_id="cda:test", source_kind="cda", short_title="Test",
                        source_signature_value="fixture")
        self.add("age_at_observation", "60", 1)
        self.add("age_at_observation", "62", 2)
        self.add("morphology", "Carcinoma", 3)
        self.add("morphology", "Adenocarcinoma", 4)
        self.add("treatment_type", "Radiation", 5)

    def add(self, field, value, number):
        c.insert_row_and_facts(
            self.db, source_id="cda:test", source_kind="cda", short_title="Test",
            subject_id="A", table_name="cda.observation", row_number=number,
            row={field: value, "data_source": "CTDC", "observed_anatomic_site": "lung"},
            facts=[(field, value, field, None)],
        )

    def decision(self, field, action, before, after):
        digest, _ = review._replacement_evidence(self.db, "test:a", field)
        return dict(subject="test:a", concept=field, disposition=action, previous_value=before,
                    candidate_value=after, evidence_sha256=digest)

    def apply(self, decisions):
        resolved = {}
        review._review_replacements(self.db, None, decisions, resolved, c.stable_id)
        c.materialize_subjects(self.db, resolved)
        return self.db.execute("SELECT * FROM clinical_subjects").fetchone()

    def test_decisions_ignore_order_and_keep_all_event_evidence(self):
        decisions = [self.decision("age_at_observation", "event_only", "60", "62"),
                     self.decision("morphology", "hold", "Carcinoma", "Adenocarcinoma"),
                     self.decision("treatment_type", "approve", "Other", "Radiation")]
        self.db.execute("UPDATE clinical_rows SET row_number=100-row_number")
        self.db.execute("UPDATE clinical_facts SET fact_id='new-'||fact_id")
        row = self.apply(decisions)
        values = json.loads(row["resolved_values_json"])
        self.assertNotIn("age_at_observation", values)
        self.assertNotIn("age_at_observation", json.loads(row["resolved_sources_json"]))
        self.assertEqual(values["morphology"], "Carcinoma")
        self.assertEqual(values["treatment_type"], "Radiation")
        self.assertEqual(len(json.loads(row["conflicts_json"])["age_at_observation"]), 2)
        self.assertEqual(self.db.execute("SELECT count(*) FROM clinical_facts").fetchone()[0], 5)

    def test_relinked_observation_requires_review(self):
        decision = self.decision("age_at_observation", "event_only", "60", "62")
        self.db.execute("UPDATE clinical_rows SET row_json=replace(row_json,'lung','brain')")
        with self.assertRaisesRegex(ValueError, "Changed replacement evidence"):
            self.apply([decision])

    def test_competing_values_cannot_be_approved_as_singleton(self):
        with self.assertRaisesRegex(ValueError, "Ambiguous replacement"):
            self.apply([self.decision("age_at_observation", "approve", "60", "62")])

    def test_singleton_cannot_be_suppressed_as_competing_events(self):
        with self.assertRaisesRegex(ValueError, "Invalid event-only"):
            self.apply([self.decision("treatment_type", "event_only", "Other", "Radiation")])


class CompetingAdditionTest(unittest.TestCase):
    def setUp(self):
        self.db = c.init_db(Path(":memory:"), replace=False)
        self.addCleanup(self.db.close)
        c.insert_source(self.db, source_id="cda:cmba", source_kind="cda", short_title="CMB-A",
                        source_signature_value="fixture")
        self.items = []
        for field, pair in [("age_at_observation", ["61", "63"]),
                            ("treatment_anatomic_site", ["Arm", "Leg"])]:
            for number, value in enumerate(pair, 1):
                row = dict(data_source="CTDC", subject_id="cmb_a.A", **{field: value})
                if field == "age_at_observation":
                    row["sex"] = "Female" if number == 2 else ""
                    table = "cda.observation"
                else:
                    row["treatment_type"] = "Biopsy"
                    table = "cda.treatment"
                c.insert_row_and_facts(
                    self.db, source_id="cda:cmba", source_kind="cda", short_title="CMB-A",
                    subject_id="A", table_name=table, row_number=number, row=row,
                    facts=[(field, value, field, None)],
                )
            digest, _ = review._replacement_evidence(self.db, "cmba:a", field)
            self.items.append(dict(subject="cmba:a", concept=field, evidence_sha256=digest))
        self.items[0]["age_at_enrollment"] = 63
        self.items[1]["ctdc_procedures"] = [
            dict(kind="surgery", procedure="Biopsy", record_id=str(i), site=site)
            for i, site in enumerate(["Upper arm", "Upper arm", "Leg"])
        ]

    def apply(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "review.json"
            path.write_text(json.dumps(dict(cda_release_fingerprint="fp", decisions=[],
                                            reviewed_source_report_digest="fixture",
                                            competing_additions=self.items)))
            with patch.object(review, "REFERENCE", path):
                resolved, meta = review.reviewed_resolutions(self.db, None, "fp", stable_id=c.stable_id)
                self.assertEqual(meta["event_only"], 2)
                counts = c.apply_reviewed_ctdc_events(self.db, "fp", resolved)
                c.materialize_subjects(self.db, resolved)
                return counts

    def test_enrollment_and_original_procedures_preserved(self):
        self.db.execute("UPDATE clinical_rows SET row_number=10-row_number")
        self.assertEqual(self.apply(), {"ctdc_enrollment": 1, "ctdc_procedure": 3})
        values = self.db.execute("SELECT resolved_values_json FROM clinical_subjects").fetchone()[0]
        self.assertEqual(json.loads(values), {"age_at_enrollment_years": "63"})
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM clinical_facts").fetchone()[0], 5)

    def test_changed_event_blocks_replay(self):
        self.db.execute("UPDATE clinical_rows SET row_json=replace(row_json,'Arm','Hand')")
        with self.assertRaisesRegex(ValueError, "Changed competing"):
            self.apply()

    def test_wrong_observation_age_blocked(self):
        self.items[0]["age_at_enrollment"] = 61
        with self.assertRaisesRegex(ValueError, "Changed CTDC enrollment"):
            self.apply()

    def test_duplicate_procedure_blocked(self):
        self.items[1]["ctdc_procedures"][1]["record_id"] = "0"
        with self.assertRaisesRegex(ValueError, "Invalid CTDC procedure"):
            self.apply()


class StageAdditionTest(unittest.TestCase):
    def setUp(self):
        self.db = c.init_db(Path(":memory:"), replace=False)
        self.addCleanup(self.db.close)

    def stage(self, title, source, field, disposition):
        subject = c.normalize_name(title) + ":a"
        sid = "cda:" + subject
        c.insert_source(self.db, source_id=sid, source_kind="cda", short_title=title,
                        source_signature_value="fixture")
        c.insert_row_and_facts(
            self.db, source_id=sid, source_kind="cda", short_title=title,
            subject_id="A", table_name="cda.observation", row_number=1,
            row=dict(data_source=source, diagnosis="Example", stage="Stage III"),
            facts=[("stage", "Stage III", "stage", None)],
        )
        digest, _ = review._replacement_evidence(self.db, subject, "stage")
        return dict(subject=subject, source=source, field=field, value="Stage III",
                    study_or_case="case", diagnosis_id="dx", disposition=disposition,
                    evidence_sha256=digest)

    def test_stage_attribution_and_myeloma_hold(self):
        items = [self.stage("CPTAC-SAR", "PDC", "ajcc_pathologic_stage", "approve"),
                 self.stage("CMB-LCA", "CTDC", "stage_of_disease", "approve"),
                 self.stage("CMB-MML", "CTDC", "stage_of_disease", "hold")]
        self.db.execute("UPDATE clinical_rows SET row_number=42")
        resolved = {}
        self.assertEqual(review._review_stage_additions(self.db, items, resolved), 2)
        c.materialize_subjects(self.db, resolved)
        for item in items:
            row = self.db.execute("SELECT * FROM clinical_subjects WHERE subject_key=?",
                                  (item["subject"],)).fetchone()
            sources = json.loads(row["resolved_sources_json"])
            if item["disposition"] == "hold":
                self.assertIsNone(row["stage"])
                self.assertNotIn("stage", sources)
            else:
                self.assertEqual(row["stage"], item["value"])
                self.assertEqual(sources["stage"]["stage_review"]["field"], item["field"])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM clinical_facts").fetchone()[0], 3)

    def test_changed_diagnosis_blocks_replay(self):
        item = self.stage("CMB-LCA", "CTDC", "stage_of_disease", "approve")
        self.db.execute("UPDATE clinical_rows SET row_json=replace(row_json,'Example','Other')")
        with self.assertRaisesRegex(ValueError, "Changed stage evidence"):
            review._review_stage_additions(self.db, [item], {})

    def test_generic_stage_cannot_be_called_pathologic(self):
        item = self.stage("CMB-LCA", "CTDC", "ajcc_pathologic_stage", "approve")
        with self.assertRaisesRegex(ValueError, "Invalid stage attribution"):
            review._review_stage_additions(self.db, [item], {})


class CmbObservationYearTest(unittest.TestCase):
    def setUp(self):
        self.db = c.init_db(Path(":memory:"), replace=False)
        self.addCleanup(self.db.close)
        c.insert_source(self.db, source_id="cda:cmblca", source_kind="cda", short_title="CMB-LCA",
                        source_signature_value="fixture")

    def decision(self, radiology, slides, source="IDC"):
        field = "year_of_observation"
        for number, year in enumerate(radiology + slides, 1):
            c.insert_row_and_facts(
                self.db, source_id="cda:cmblca", source_kind="cda", short_title="CMB-LCA",
                subject_id="A", table_name="cda.observation", row_number=number,
                row=dict(data_source=source, year_of_observation=year),
                facts=[(field, year, field, "year")],
            )
        digest, _ = review._replacement_evidence(self.db, "cmblca:a", field)
        return dict(subject="cmblca:a", evidence_sha256=digest,
                    radiology_years=radiology, slide_years=slides)

    def test_mixed_years_have_no_fallback(self):
        item = self.decision(["1959"], ["2024"])
        self.db.execute("UPDATE clinical_rows SET row_number=10-row_number")
        resolved = {}
        self.assertEqual(review._review_cmb_years(self.db, [item], resolved), 1)
        c.materialize_subjects(self.db, resolved)
        row = self.db.execute("SELECT * FROM clinical_subjects").fetchone()
        for column in ["resolved_values_json", "resolved_sources_json"]:
            self.assertNotIn("year_of_observation", json.loads(row[column]))
        self.assertEqual(self.db.execute("SELECT count(*) FROM clinical_facts").fetchone()[0], 2)

    def test_single_radiology_year(self):
        resolved = {}
        review._review_cmb_years(self.db, [self.decision(["1959"], [])], resolved)
        self.assertEqual(resolved, {("cmblca:a", "year_of_observation"): None})

    def test_slide_years_require_competition(self):
        item = self.decision([], ["2023", "2025"])
        self.assertEqual(review._review_cmb_years(self.db, [item], {}), 1)
        item["slide_years"].pop()
        with self.assertRaisesRegex(ValueError, "Changed CMB"):
            review._review_cmb_years(self.db, [item], {})

    def test_single_slide_year_is_protected(self):
        with self.assertRaisesRegex(ValueError, "Changed CMB"):
            review._review_cmb_years(self.db, [self.decision([], ["2024"])], {})

    def test_non_idc_date_blocked(self):
        with self.assertRaisesRegex(ValueError, "Invalid IDC"):
            review._review_cmb_years(self.db, [self.decision(["1959"], [], "CTDC")], {})


class SingleAdditionTest(unittest.TestCase):
    def setUp(self):
        self.db = c.init_db(Path(":memory:"), replace=False)
        self.addCleanup(self.db.close)
        c.insert_source(self.db, source_id="cda:cmba", source_kind="cda", short_title="CMB-A",
                        source_signature_value="fixture")

    def add(self, field, value, action, number=1, **extra):
        c.insert_row_and_facts(
            self.db, source_id="cda:cmba", source_kind="cda", short_title="CMB-A",
            subject_id="A", table_name="cda.observation", row_number=number,
            row=dict(subject_id="cmb_a.A", data_source="CTDC", sex="male", **{field: value}),
            facts=[(field, value, field, None)],
        )
        digest, _ = review._replacement_evidence(self.db, "cmba:a", field)
        return dict(subject="cmba:a", concept=field, value=value, disposition=action,
                    evidence_sha256=digest, **extra)

    def test_accept_hold_and_preserve_disputed_site(self):
        categories = ["Black or African American", "American Indian or Alaska Native"]
        items = [self.add("race", "More than one race", "approve", categories=categories),
                 self.add("sex_at_birth", "Male", "hold", 2),
                 self.add("treatment_anatomic_site", "ilium", "event_only", 3,
                          preferred_site="Ileum", mapping_status="disputed")]
        self.db.execute("UPDATE clinical_rows SET row_number=10-row_number")
        resolved = {}
        self.assertEqual(review._review_single_additions(self.db, items, resolved), (1, 1))
        c.materialize_subjects(self.db, resolved)
        row = self.db.execute("SELECT * FROM clinical_subjects").fetchone()
        self.assertEqual(json.loads(row["resolved_values_json"]), {"race": "More than one race"})
        src = json.loads(row["resolved_sources_json"])
        self.assertEqual(src["race"]["addition_review"]["categories"], categories)
        fact = self.db.execute("SELECT * FROM clinical_facts WHERE concept='treatment_anatomic_site'").fetchone()
        self.assertEqual(fact["value_text"], "ilium")
        self.assertEqual(json.loads(fact["provenance_json"])["addition_review"]["preferred_site"], "Ileum")

    def test_same_age_on_multiple_events_imported_once(self):
        self.add("age_at_observation", "49", "enrollment")
        item = self.add("age_at_observation", "49", "enrollment", 2, age_at_enrollment=49)
        resolved = {}
        self.assertEqual(review._review_single_additions(self.db, [item], resolved), (0, 1))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "review.json"
            path.write_text(json.dumps(dict(cda_release_fingerprint="fp", single_additions=[item])))
            with patch.object(review, "REFERENCE", path):
                self.assertEqual(c.apply_reviewed_ctdc_events(self.db, "fp", resolved), {"ctdc_enrollment": 1})
        c.materialize_subjects(self.db, resolved)
        row = self.db.execute("SELECT * FROM clinical_subjects").fetchone()
        self.assertEqual(json.loads(row["resolved_values_json"]), {"age_at_enrollment_years": "49"})

    def test_changed_evidence_or_duplicate_rejected(self):
        item = self.add("grade", "G2", "approve")
        with self.assertRaisesRegex(ValueError, "Changed single"):
            review._review_single_additions(self.db, [item, item], {})
        self.add("grade", "G3", "approve", 2)
        with self.assertRaisesRegex(ValueError, "Changed single"):
            review._review_single_additions(self.db, [item], {})

    def test_gender_cannot_be_promoted(self):
        with self.assertRaisesRegex(ValueError, "Changed single"):
            review._review_single_additions(self.db, [self.add("sex_at_birth", "Male", "approve")], {})


class EvidenceOnlyReviewTest(unittest.TestCase):
    def setUp(self):
        self.db = c.init_db(Path(":memory:"), replace=False)
        self.addCleanup(self.db.close)
        c.insert_source(self.db, source_id="cda:cm", source_kind="cda", short_title="CM",
                        source_signature_value="fixture")

    def add(self, source, field, value, number):
        c.insert_row_and_facts(
            self.db, source_id="cda:cm", source_kind="cda", short_title="CM",
            subject_id="A", table_name="cda.observation", row_number=number,
            row=dict(data_source=source, **{field: value}), facts=[(field, value, field, None)],
        )
        return review._replacement_evidence(self.db, "cm:a", field)[0]

    def test_stage_hold_selects_source_and_keeps_both(self):
        self.add("PDC", "stage", "Stage IIIB", 1)
        digest = self.add("GDC", "stage", "Stage IB", 2)
        hold = dict(subject="cm:a", evidence_sha256=digest, GDC_case="g", PDC_case="p",
                    GDC_pathologic_stage="Stage IB", PDC_pathologic_stage="Stage IIIB")
        self.db.execute("UPDATE clinical_rows SET row_number=10-row_number")
        resolutions = {}
        review._hold_competing_stages(self.db, [hold], resolutions)
        c.materialize_subjects(self.db, resolutions)
        row = self.db.execute("SELECT * FROM clinical_subjects").fetchone()
        self.assertEqual(row["stage"], "Stage IB")
        self.assertEqual(json.loads(row["resolved_sources_json"])["stage"]["stage_review"]["source"], "GDC")
        self.assertEqual(len(json.loads(row["conflicts_json"])["stage"]), 2)
        with self.assertRaisesRegex(ValueError, "Invalid stage conflict"):
            review._hold_competing_stages(self.db, [dict(hold, GDC_pathologic_stage="Stage I")], {})

    def test_false_site_loss_requires_both_labels(self):
        field = "observed_anatomic_site"
        self.add("GDC", field, "colon", 1)
        digest = self.add("GC", field, "intestine", 2)
        item = dict(subject="cm:a", concept=field, summary="", evidence_sha256=digest)
        manifest = {"evidence_only": [item]}
        resolved = {}
        self.assertEqual(review._review_evidence_only(self.db, None, manifest, resolved, c.stable_id), (1, 0))
        self.assertEqual(resolved, {})
        self.db.execute("DELETE FROM clinical_facts WHERE value_text='colon'")
        with self.assertRaisesRegex(ValueError, "Changed December evidence"):
            review._review_evidence_only(self.db, None, manifest, {}, c.stable_id)

    def test_current_value_cannot_be_archived(self):
        digest = self.add("IDC", "primary_diagnosis", "AML", 1)
        item = dict(subject="cm:a", concept="primary_diagnosis", summary="AML",
                    evidence_sha256=digest, group="IDC diagnosis", history=[dict(value_normalized="aml")])
        with self.assertRaisesRegex(ValueError, "Retained label is current"):
            review._review_evidence_only(self.db, None, {"evidence_only": [item]}, {}, c.stable_id)

    def test_formatting_exception_preserves_combination_membership(self):
        digest = self.add("CTDC", "therapeutic_agent", "A, B", 1)
        item = dict(subject="cm:a", concept="therapeutic_agent", summary="A, B",
                    evidence_sha256=digest, group="regimen formatting", format_only=["b + a"])
        manifest = {"evidence_only": [item]}
        self.assertEqual(review._review_evidence_only(self.db, None, manifest, {}, c.stable_id), (1, 0))
        for labels in (["a + c"], ["a", "b"], ["a + b + b"]):
            item["format_only"] = labels
            with self.assertRaisesRegex(ValueError, "Invalid regimen"):
                review._review_evidence_only(self.db, None, manifest, {}, c.stable_id)
