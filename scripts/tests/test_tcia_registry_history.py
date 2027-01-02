import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import tcia_registry_history as history
from scripts import tcia_metadata_change_report as changes


class HistoryTests(unittest.TestCase):
    def test_baselines(self):
        f = "a" * 64
        plan = {"previous_release_fingerprint": f}
        manifest = {"release_fingerprint": f}
        report = {"baseline_release_fingerprint": f}
        self.assertEqual(history.check_baseline(manifest, plan, report), f)
        for args in (({}, plan), (manifest, {}), (manifest, plan, {}),
                     (manifest, {"previous_release_fingerprint": "b" * 64}),
                     (manifest, plan, {"baseline_release_fingerprint": "b" * 64})):
            with self.assertRaises(ValueError):
                history.check_baseline(*args)

    def test_bound_restore_and_rollback(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE correction_effects(effect_id, payload, effect_status, build_fingerprint)")
        rows = [("a", "old", "approved", ""), ("b", "new", "approved", "")]
        conn.executemany("INSERT INTO correction_effects VALUES (?,?,?,?)", rows)
        conn.commit()
        pin = history.digest([(*r[:2], "consumed", history.REPORT) for r in rows])
        with patch.multiple(history, COUNT=2, ROWS=pin):
            for sql in ("UPDATE correction_effects SET payload='wrong' WHERE effect_id='a'",
                        "DELETE FROM correction_effects WHERE effect_id='a'",
                        "INSERT INTO correction_effects VALUES ('c','extra','approved','')"):
                with conn:
                    conn.execute(sql)
                with self.assertRaises(ValueError):
                    history.restore(conn)
                self.assertEqual(conn.execute("SELECT count(*) FROM correction_effects "
                                             "WHERE effect_status='consumed'").fetchone()[0], 0)
                with conn:
                    conn.execute("DELETE FROM correction_effects")
                    conn.executemany("INSERT INTO correction_effects VALUES (?,?,?,?)", rows)
            self.assertEqual(history.restore(conn), 2)
            self.assertEqual(history.restore(conn), 0)
            with conn:
                conn.execute("UPDATE correction_effects SET effect_status='approved' WHERE effect_id='a'")
            with self.assertRaises(ValueError):
                history.restore(conn)

    def test_replay_checks_unchanged_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            path.write_text(json.dumps({
                "schema_version": 1, "semantic_changes": [], "warnings": [],
                "comparisons": [{"asset": "public"}, {"asset": "participant"}],
                "baseline_modes": [], "primary_key_migrations": [],
                "accepted_geometry_refreshes": [],
            }))
            with patch.object(sys, "argv", ["report", "--existing-report", str(path),
                                           "--explanations-db", "fixture"]), patch.object(
                changes, "load_explanations", return_value=([], [], [])
            ) as loader:
                self.assertEqual(changes.main(), 0)
            self.assertEqual(loader.call_args.kwargs["allowed_artifacts"],
                             {"public_non_dicom", "participant_inventory"})

    def test_workflow_guards(self):
        workflows = Path(__file__).resolve().parents[2] / ".github/workflows"
        source = (workflows / "update-snapshot.yml").read_text()
        restore = source.index("tcia_registry_history.py restore")
        self.assertLess(source.index("stage-prior"), restore)
        self.assertLess(restore, source.index("tcia_correction_registry.py build"))
        build = (workflows / "build-metadata-v2-preview.yml").read_text()
        self.assertEqual(build.count("tcia_registry_history.py check"), 2)
        resume = (workflows / "resume-metadata-v2-release.yml").read_text()
        self.assertLess(resume.index("tcia_registry_history.py check"), resume.index("consume-explanations"))
