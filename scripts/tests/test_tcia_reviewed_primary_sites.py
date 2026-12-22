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


class ArchiveSites(unittest.TestCase):
    def setUp(self):
        self.db = clinical.init_db(Path(":memory:"), replace=False)
        self.addCleanup(self.db.close)

    def add(self, title, subject, kind, table, column, value, sample=""):
        source = f"{title}:{subject}:{column}:{value}"
        clinical.insert_source(self.db, source_id=source, source_kind=kind,
                               short_title=title, source_signature_value="test")
        clinical.insert_row_and_facts(
            self.db, source_id=source, source_kind=kind, short_title=title,
            subject_id=subject, table_name=table, row_number=1,
            row={column: value, "Sample Type": sample},
            facts=[("primary_site", value, column, None)] if value else [],
        )

    def test_new_and_reused_sites(self):
        for title, subject in [("TCGA-OV", "TCGA-24-2290"), ("TCGA-OV", "unmatched"),
                               ("CPTAC-HNSCC", "C3L-00977"), ("OTHER", "C3L-00977")]:
            self.add(title, subject, "cda", "cda.subject", "subject_id", "")
            self.add(title, subject, "cda", "cda.observation", "observed_anatomic_site", "Liver")
        self.add("CPTAC-HNSCC", "C3L-00977", "idc_clinical", "idc",
                 "primary_site", "Other and ill-defined sites")
        result = clinical.apply_archive_primary_sites(self.db)
        self.assertEqual(result["held"], 0)
        self.assertEqual(result["separated"], 4)
        self.assertEqual(clinical.apply_archive_primary_sites(self.db)["explicit_facts"], 0)
        clinical.materialize_subjects(self.db)
        values = dict(self.db.execute("SELECT subject_key,primary_site FROM clinical_subjects"))
        self.assertEqual(values["tcgaov:tcga-24-2290"], "Retroperitoneum and peritoneum")
        self.assertIsNone(values["tcgaov:unmatched"])
        self.assertIsNone(values["other:c3l-00977"])
        self.assertEqual(values["cptachnscc:c3l-00977"],
                         "Other and ill-defined sites in lip, oral cavity and pharynx")
        self.assertEqual(self.db.execute("SELECT count(*) FROM clinical_facts "
                         "WHERE concept='observed_anatomic_site'").fetchone()[0], 4)

    def test_tcia_conflict_and_specimen_roles(self):
        for column, value in [("Site", "Oral cavity"), ("Cancer subsite of origin", "Tonsil")]:
            self.add("HNSCC", "HNSCC-01-0193", "tcia_clinical_download", "official", column, value)
        for sample, value in [("Primary", "Breast"), ("Metastasis", "Brain"), ("", "Liver")]:
            self.add("AURORA-Metastatic-Breast-Multiomics", "a", "tcia_clinical_download",
                     "official", "Anatomic Site", value, sample)
        self.assertEqual(clinical.separate_observed_sites(self.db), 2)
        with self.assertRaisesRegex(ValueError, "Changed reviewed primary site"):
            clinical.materialize_subjects(self.db)
        with patch.object(clinical, "SITE_DECISIONS") as decisions:
            decisions.read_text.return_value = "{}"
            clinical.materialize_subjects(self.db)
        values = dict(self.db.execute("SELECT short_title,primary_site FROM clinical_subjects"))
        self.assertEqual(values["AURORA-Metastatic-Breast-Multiomics"], "Breast")
        self.assertIsNone(values["HNSCC"])

    def test_unreviewed_disagreement_stops_build(self):
        self.add("CPTAC-HNSCC", "C3L-00977", "cda", "cda.subject", "subject_id", "")
        self.add("CPTAC-HNSCC", "C3L-00977", "idc_clinical", "idc", "primary_site", "Kidney")
        with self.assertRaisesRegex(ValueError, "New explicit"):
            clinical.apply_archive_primary_sites(self.db)

    def test_live_cptac_comparison_rejects_changed_and_duplicate_records(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "test.csv"
            path.write_text("dataset,subject_id,gdc_case_id,gdc_project,gdc_primary_site\n"
                            "CPTAC-A,case-a,one,CPTAC-3,Breast\n")
            row = dict(submitter_id="CASE-A", case_id="one", project={"project_id": "CPTAC-3"},
                       primary_site=["BREAST"])
            with patch.object(clinical, "PRIMARY_SITE_EVIDENCE", path):
                self.assertEqual(clinical.verify_cptac_site_reference([row]), 1)
                for data in ([], [row, row], [dict(row, primary_site="Ovary")]):
                    with self.assertRaisesRegex(ValueError, "Changed or ambiguous"):
                        clinical.verify_cptac_site_reference(data)

    def test_approved_site_evidence_is_order_independent_and_required(self):
        for subject in ("TCGA-24-2290", "TCGA-29-1766", "TCGA-36-2529"):
            self.add("TCGA-OV", subject, "cda", "cda.subject", "subject_id", "")
        clinical.apply_archive_primary_sites(self.db)
        self.db.execute("UPDATE clinical_rows SET row_number=10000-row_number")
        clinical.materialize_subjects(self.db)
        rows = list(self.db.execute("SELECT primary_site,conflicts_json FROM clinical_subjects"))
        self.assertEqual(len(rows), 3)
        for value, conflicts in rows:
            self.assertEqual(value, "Retroperitoneum and peritoneum")
            self.assertEqual(len(json.loads(conflicts)["primary_site"]), 2)
        self.db.execute("UPDATE clinical_rows SET row_json='{}' WHERE source_id LIKE 'archive-site:pdc:%'")
        with self.assertRaisesRegex(ValueError, "Changed reviewed primary site"):
            clinical.materialize_subjects(self.db)
