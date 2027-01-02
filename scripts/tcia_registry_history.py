"""Guard release lineage and restore the exact December 23 consumption record."""
import argparse
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

# Run 51364025928, immutable release tcia-metadata-v2-2026.12.23-0de4da644fe6.
# Registry gzip SHA256 8e31aca7bc6dcb05c1d506e3d3ccd3e006f6772a4f7603a8759a9893b5eb7ef2.
# Digest covers every column of the ordered, consumed rows, including both hashes.
REPORT = "ec9da9c5d1dfbd013600bdc4e95e170d581a7d0de21c08a60ccd3fee151be039"
ROWS = "6427a8eacf3648c1f7b2ffbeeae8aeb7f2aa0685aaf9bede8916faec2a51bcce"
BASELINE = "983c96f8b9e6c75c5f7608a83f1b85667703357a2fd895014aa01dd3a27d35a9"
COUNT = 2607


def digest(rows):
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()


def verify_consumption(conn):
    rows = conn.execute(
        "SELECT * FROM correction_effects WHERE build_fingerprint=? ORDER BY effect_id",
        (REPORT,),
    ).fetchall()
    if len(rows) != COUNT or digest(rows) != ROWS:
        raise ValueError("December 23 consumption history is incomplete or altered")


def restore(conn):
    # Only on a staged copy of the December 27 registry, before importing new approvals.
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM correction_effects WHERE build_fingerprint=?",
                        (REPORT,)).fetchone():
            verify_consumption(conn)
            return 0
        rows = conn.execute(
            "SELECT * FROM correction_effects WHERE effect_status='approved' "
            "AND build_fingerprint='' ORDER BY effect_id"
        ).fetchall()
        target = [(*row[:-2], "consumed", REPORT) for row in rows]
        if len(rows) != COUNT or digest(target) != ROWS:
            raise ValueError("Historical approvals differ from the verified December 23 set")
        conn.executemany(
            "UPDATE correction_effects SET effect_status='consumed', build_fingerprint=? "
            "WHERE effect_id=? AND effect_status='approved' AND build_fingerprint=''",
            [(REPORT, row[0]) for row in rows],
        )
        verify_consumption(conn)
        return len(rows)


def check_baseline(manifest, plan, report=None):
    fingerprint = manifest.get("release_fingerprint")
    if not isinstance(fingerprint, str) or not re.fullmatch("[0-9a-f]{64}", fingerprint):
        raise ValueError("Missing or invalid release baseline")
    if plan.get("previous_release_fingerprint") != fingerprint or (
        report is not None and report.get("baseline_release_fingerprint") != fingerprint
    ):
        raise ValueError("Source and build baselines differ. Restart the source refresh.")
    return fingerprint


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("restore", "check"))
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--db", type=Path, required=True)
    args = parser.parse_args()
    report = None
    if args.stage == "check":
        report = json.loads(Path("dist/metadata_change_report.json").read_text())
        if not isinstance(report, dict):
            raise ValueError("Invalid source report")
    fingerprint = check_baseline(
        json.loads(args.manifest.read_text()),
        json.loads(Path("dist/tcia_selective_release_plan.json").read_text()),
        report,
    )
    mode = "rw" if args.stage == "restore" else "ro"
    with closing(sqlite3.connect(f"file:{args.db}?mode={mode}", uri=True)) as conn:
        if args.stage == "restore" and fingerprint == BASELINE:
            print(f"Restored {restore(conn)} historical effects from report {REPORT}")
        verify_consumption(conn)
    print(f"Verified source baseline {fingerprint} and {COUNT} historical effects")


if __name__ == "__main__":
    main()
