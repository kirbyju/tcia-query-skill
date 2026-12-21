"""Apply the field-specific December CDA dispositions to the reviewed snapshot."""

import hashlib
import json
from pathlib import Path
import sqlite3


REFERENCE = Path(__file__).resolve().parents[1] / "references/cda-december-2026-resolutions.json"
HISTORY_KIND = "cda_review_history"


def _fact_matches(conn, subject, concept, fact_id, evidence):
    row = conn.execute(
        """SELECT r.row_json FROM clinical_facts f JOIN clinical_rows r USING (source_row_id)
           WHERE f.fact_id = ? AND f.subject_key = ? AND f.concept = ?
                 AND f.value_normalized = ? AND r.row_sha256 = ?
                 AND f.qc_excluded = 0""",
        (fact_id, subject, concept, evidence["value_normalized"], evidence["row_sha256"]),
    ).fetchone()
    return row is not None and hashlib.sha256(row[0].encode()).hexdigest() == evidence["row_sha256"]


def _insert_record(conn, table, record):
    columns = ", ".join(record)
    placeholders = ", ".join("?" for _ in record)
    conn.execute(
        f"INSERT INTO {table} ({columns}) VALUES ({placeholders}) ON CONFLICT DO NOTHING",
        tuple(record.values()),
    )


def _recover_observation(conn, previous, decision, stable_id):
    subject, concept = decision["subject"], decision["concept"]
    evidence = decision["retained_evidence"]
    original_id = evidence["fact_id"]
    history_id = stable_id(HISTORY_KIND, original_id)
    for fact_id in (original_id, history_id):
        if _fact_matches(conn, subject, concept, fact_id, evidence):
            return fact_id
    source_id = decision.get("historical_source_id")
    if previous is None or not source_id:
        raise ValueError(f"Missing reviewed CDA observation for {subject}/{concept}")
    for fact_id in (original_id, history_id):
        if _fact_matches(previous, subject, concept, fact_id, evidence):
            break
    else:
        raise ValueError(f"Missing historical CDA observation for {subject}/{concept}")

    fact = dict(previous.execute(
        "SELECT * FROM clinical_facts WHERE fact_id = ?", (fact_id,),
    ).fetchone())
    history_source_id = f"{HISTORY_KIND}:{source_id}"
    expected_source_id = history_source_id if fact_id == history_id else source_id
    if fact["source_id"] != expected_source_id:
        raise ValueError(f"Unexpected historical CDA source for {subject}/{concept}")
    row = dict(previous.execute(
        "SELECT * FROM clinical_rows WHERE source_row_id = ?", (fact["source_row_id"],),
    ).fetchone())
    source = dict(previous.execute(
        "SELECT * FROM clinical_sources WHERE source_id = ?", (expected_source_id,),
    ).fetchone())
    if fact_id == original_id:
        source.update(
            source_id=history_source_id,
            source_kind=HISTORY_KIND,
            source_priority=0,
            source_lineage=f"{HISTORY_KIND}:{source['source_lineage']}",
            provenance_json=json.dumps(
                {
                    "original_source_id": source_id,
                    "original_source_kind": source["source_kind"],
                    "original_source_lineage": source["source_lineage"],
                    "original_source_priority": source["source_priority"],
                    "original_provenance": json.loads(source["provenance_json"] or "{}"),
                },
                sort_keys=True,
            ),
        )
        row.update(
            source_id=history_source_id,
            source_row_id=stable_id(HISTORY_KIND, row["source_row_id"]),
        )
        fact.update(
            fact_id=history_id,
            source_row_id=row["source_row_id"],
            source_id=history_source_id,
            source_kind=HISTORY_KIND,
            source_priority=0,
        )
    _insert_record(conn, "clinical_sources", source)
    _insert_record(conn, "clinical_rows", row)
    _insert_record(conn, "clinical_facts", fact)
    if not _fact_matches(conn, subject, concept, history_id, evidence):
        raise ValueError(f"Conflicting historical CDA observation for {subject}/{concept}")
    return history_id


def reviewed_resolutions(conn, previous_db, release_fingerprint, *, stable_id):
    raw = REFERENCE.read_bytes()
    review = json.loads(raw)
    if release_fingerprint != review["cda_release_fingerprint"]:
        return {}, None

    resolutions = {}
    previous = None
    try:
        if previous_db is not None and previous_db.is_file():
            previous = sqlite3.connect(f"{previous_db.resolve().as_uri()}?mode=ro", uri=True)
            previous.row_factory = sqlite3.Row
        approved = 0
        historical = 0
        for decision in review["decisions"]:
            subject, concept = key = decision["subject"], decision["concept"]
            candidates = decision["candidate_evidence"]
            if not candidates or not all(
                _fact_matches(conn, subject, concept, item["fact_id"], item)
                for item in candidates
            ):
                raise ValueError(f"Changed December CDA candidate evidence for {subject}/{concept}")
            if key in resolutions:
                raise ValueError(f"Duplicate December CDA decision for {subject}/{concept}")
            if decision["disposition"] == "approve":
                approved += 1
                resolutions[key] = (candidates[0]["fact_id"], decision["candidate_value"])
            elif decision["disposition"] == "hold":
                retained_id = _recover_observation(conn, previous, decision, stable_id)
                historical += retained_id != decision["retained_evidence"]["fact_id"]
                resolutions[key] = (retained_id, decision["previous_value"])
            else:
                raise ValueError(f"Unknown December CDA disposition for {subject}/{concept}")
    finally:
        if previous is not None:
            previous.close()
    return resolutions, {
        "approved": approved,
        "held": len(resolutions) - approved,
        "historical_observations": historical,
        "review_manifest_sha256": hashlib.sha256(raw).hexdigest(),
        "reviewed_source_report_digest": review["reviewed_source_report_digest"],
    }
