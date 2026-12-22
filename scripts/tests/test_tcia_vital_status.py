import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tcia_clinical_metadata as c


class VitalStatusTest(unittest.TestCase):
    def setUp(self):
        self.db = c.init_db(Path(":memory:"), replace=False)
        self.addCleanup(self.db.close)
        self.approved = c.cptac_status_evidence()["cptachnscc:c3n-01645"]
        self.case = dict(project={"project_id": self.approved["project"]},
                         case_id=self.approved["gdc_case"], submitter_id="C3N-01645",
                         demographic={"demographic_id": self.approved["demographic"],
                                      "vital_status": "Dead", "days_to_death": 563})
        self.add_subject("C3N-01645")

    def add_subject(self, subject, title="CPTAC-HNSCC"):
        source = "cda:" + title
        c.insert_source(self.db, source_id=source, source_kind="cda", short_title=title,
                        source_signature_value="fixture")
        for n, status in enumerate(["", "Alive", "Dead"], 1):
            c.insert_row_and_facts(
                self.db, source_id=source, source_kind="cda", short_title=title,
                subject_id=subject, table_name="cda.observation" if status else "cda.subject",
                row_number=n, row={"subject": subject, "vital_status": status, "diagnosis": "example"},
                facts=[("vital_status", status, "vital_status", None)] if status else [],
            )

    def test_exact_status_independent_of_timing_and_observation_order(self):
        self.case["demographic"]["days_to_death"] = 999
        self.add_subject("C3N-01645", "CPTAC-CM")
        self.assertEqual(c.apply_cptac_vital_status(self.db, [self.case])["matched"], 1)
        self.db.execute("UPDATE clinical_rows SET row_number=99-row_number, "
                        "row_json=replace(row_json,'example','amended') WHERE table_name='cda.observation'")
        self.db.execute("UPDATE clinical_facts SET fact_id=value_text||subject_key WHERE source_kind='cda'")
        c.materialize_subjects(self.db)
        rows = {r["short_title"]: r for r in self.db.execute("SELECT * FROM clinical_subjects")}
        selected = rows["CPTAC-HNSCC"]
        self.assertEqual(selected["vital_status"], "Dead")
        self.assertIsNone(selected["days_to_death"])
        self.assertEqual(len(json.loads(selected["conflicts_json"])["vital_status"]), 2)
        self.assertIsNone(rows["CPTAC-CM"]["vital_status"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM clinical_facts "
                                        "WHERE source_kind='cda'").fetchone()[0], 4)

    def test_ambiguous_or_changed_current_record_cannot_reuse_approval(self):
        for cases in ([], [self.case, self.case], [dict(self.case, case_id="different")],
                      [dict(self.case, demographic=dict(self.case["demographic"], vital_status="Alive"))]):
            with self.assertRaisesRegex(ValueError, "Changed or ambiguous"):
                c.apply_cptac_vital_status(self.db, cases)

    def test_pending_case_keeps_baseline_independent_of_fact_id(self):
        evidence = next(r for r in c.cptac_status_evidence().values()
                        if r["action"] == "retain_pending_review" and r["baseline"] == "Alive")
        self.add_subject(evidence["subject"], evidence["dataset"])
        c.apply_cptac_vital_status(self.db, None)
        for status in ("Alive", "Dead"):
            self.db.execute("UPDATE clinical_facts SET fact_id=(value_text=?)||value_text||subject_key "
                            "WHERE source_kind='cda'", (status,))
            c.materialize_subjects(self.db)
            result = self.db.execute("SELECT vital_status FROM clinical_subjects "
                                     "WHERE short_title=? AND subject_id=?",
                                     (evidence["dataset"], evidence["subject"])).fetchone()
            self.assertEqual(result[0], "Alive")

    def test_reviewed_death_interval_preserves_later_follow_up_warning(self):
        self.case.update(index_date="Diagnosis", follow_ups=[{"days_to_follow_up": 584}])
        c.apply_cptac_vital_status(self.db, [self.case])
        self.assertEqual(c.apply_cptac_death_intervals(self.db, [self.case]), 1)
        c.materialize_clinical_qc(self.db)
        c.materialize_subjects(self.db)
        row = self.db.execute("SELECT * FROM clinical_subjects").fetchone()
        self.assertEqual((row["vital_status"], row["days_to_death"]), ("Dead", "563"))
        warning = self.db.execute("SELECT original_value, resolved_value FROM clinical_qc_findings "
                                  "WHERE rule_id='reviewed_cptac_death_interval'").fetchone()
        self.assertEqual(tuple(warning), ("days_to_follow_up=584", "563"))

    def test_interval_requires_approved_owner_and_matching_live_evidence(self):
        self.assertEqual(c.apply_cptac_death_intervals(self.db, None), 0)
        c.apply_cptac_vital_status(self.db, None)
        for cases in ([], [dict(self.case, index_date="Enrollment")],
                      [dict(self.case, index_date="Diagnosis",
                            demographic=dict(self.case["demographic"], days_to_death=584))]):
            with self.assertRaisesRegex(ValueError, "Changed GDC death interval"):
                c.apply_cptac_death_intervals(self.db, cases)
        self.assertEqual(c.apply_cptac_death_intervals(self.db, None), 1)

    def test_batch_approval_separates_status_from_interval_and_warning(self):
        self.add_subject("C3L-00455", "CPTAC-AML")
        self.add_subject("C3N-01517", "CPTAC-GBM")
        self.assertEqual(c.apply_cptac_vital_status(self.db, None)["matched"], 3)
        self.assertEqual(c.apply_cptac_death_intervals(self.db, None), 2)
        c.materialize_clinical_qc(self.db)
        c.materialize_subjects(self.db)
        results = {r["subject_id"]: (r["vital_status"], r["days_to_death"])
                   for r in self.db.execute("SELECT * FROM clinical_subjects")}
        self.assertEqual(results["C3L-00455"], ("Dead", "521"))
        self.assertEqual(results["C3N-01517"], ("Dead", None))
        warnings = self.db.execute("SELECT subject_id FROM clinical_qc_findings "
                                   "WHERE rule_id='reviewed_cptac_death_interval'")
        self.assertEqual([r[0] for r in warnings], ["C3N-01645"])

    def test_held_days_never_fall_back_and_approved_zero_is_preserved(self):
        self.add_subject("C3L-04787", "CPTAC-CM")
        self.add_subject("C3N-03005", "CPTAC-UCEC")
        self.add_subject("C3N-02723", "CPTAC-CCRCC")
        c.insert_row_and_facts(
            self.db, source_id="cda:CPTAC-UCEC", source_kind="cda",
            short_title="CPTAC-UCEC", subject_id="C3N-03005",
            table_name="cda.observation", row_number=4, row={"days_to_death": 0},
            facts=[("days_to_death", "0", "days_to_death", "days")],
        )
        c.apply_cptac_vital_status(self.db, None)
        self.assertEqual(c.apply_cptac_death_intervals(self.db, None), 2)
        c.materialize_clinical_qc(self.db)
        c.materialize_subjects(self.db)
        results = {r["subject_id"]: (r["vital_status"], r["days_to_death"])
                   for r in self.db.execute("SELECT * FROM clinical_subjects")}
        self.assertEqual(results["C3L-04787"], ("Dead", "0"))
        self.assertEqual(results["C3N-03005"], ("Dead", None))
        self.assertEqual(results["C3N-02723"], ("Dead", None))
        held = self.db.execute("SELECT subject_id, original_value FROM clinical_qc_findings "
                               "WHERE rule_id='held_cptac_death_interval'")
        self.assertEqual(dict(held), {"C3N-03005": "0", "C3N-02723": "-6"})

    def test_single_repository_uses_actual_demographic_and_holds_unknown_index(self):
        for subject in ("C3L-00395", "C3L-03350", "C3N-02591"):
            self.add_subject(subject, "CPTAC-PDA")
        self.assertEqual(c.apply_cptac_vital_status(self.db, None)["matched"], 4)
        self.assertEqual(c.apply_cptac_death_intervals(self.db, None), 3)
        c.materialize_clinical_qc(self.db)
        c.materialize_subjects(self.db)
        rows = {r["subject_id"]: r for r in self.db.execute("SELECT * FROM clinical_subjects")}
        for subject, days, repo in (("C3L-00395", "1099", "pdc"), ("C3L-03350", None, "pdc"),
                                    ("C3N-02591", "525", "gdc")):
            row = rows[subject]
            self.assertEqual((row["vital_status"], row["days_to_death"]), ("Dead", days))
            sources = json.loads(row["resolved_sources_json"])
            self.assertEqual(sources["vital_status"]["source_kind"], repo + "_cptac_vital_status")
            if days:
                self.assertEqual(sources["days_to_death"], sources["vital_status"])
        self.assertEqual(self.db.execute("SELECT original_value FROM clinical_qc_findings "
                                         "WHERE rule_id='held_cptac_death_interval'").fetchone()[0], "613")

    def test_new_gdc_match_for_pdc_only_case_requires_review(self):
        self.add_subject("C3L-00395", "CPTAC-PDA")
        with self.assertRaisesRegex(ValueError, "New GDC evidence"):
            c.apply_cptac_vital_status(self.db, [self.case, dict(self.case, submitter_id="C3L-00395")])

    def test_single_gdc_interval_change_requires_review(self):
        self.add_subject("C3N-02591", "CPTAC-PDA")
        item = c.single_repository_decisions()["cptacpda:c3n-02591"]
        record = item["records"][0]
        changed = dict(case_id=record["case_id"], project={"project_id": record["project"]},
                       submitter_id=item["subject"], index_date="Diagnosis",
                       demographic={"demographic_id": record["demographic_id"],
                                    "vital_status": "Dead", "days_to_death": 526})
        with self.assertRaisesRegex(ValueError, "Changed single-repository"):
            c.apply_cptac_vital_status(self.db, [self.case, changed])
