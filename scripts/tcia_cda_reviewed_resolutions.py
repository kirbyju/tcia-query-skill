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


def _retain_missing_ctdc_status(conn, previous, decision, stable_id):
    """Retain the reviewed September observation only while December omits status."""
    subject = decision["subject"]
    value = decision["previous_value"]
    source = "cda:" + subject.split(":")[0]
    if (decision["concept"] != "vital_status" or value not in {"Alive", "Dead"}
            or decision["historical_source_id"] != source
            or decision["retained_evidence"]["value_normalized"] != value.casefold()):
        raise ValueError(f"Invalid CTDC status decision for {subject}")
    active = conn.execute(
        """SELECT 1 FROM clinical_facts f JOIN clinical_rows r USING (source_row_id)
           WHERE f.subject_key=? AND f.source_id=? AND f.source_kind='cda'
             AND r.table_name='cda.observation'
             AND json_extract(r.row_json, '$.data_source')='CTDC'
             AND json_extract(r.row_json, '$.subject_id')=? LIMIT 1""",
        (subject, source, decision["ctdc_subject_id"]),
    ).fetchone()
    competing = conn.execute(
        """SELECT 1 FROM clinical_facts WHERE subject_key=? AND concept='vital_status'
           AND source_kind!=? LIMIT 1""", (subject, HISTORY_KIND),
    ).fetchone()
    if not active or competing:
        raise ValueError(f"Changed December CTDC status evidence for {subject}")
    fact_id = _recover_observation(conn, previous, decision, stable_id)
    retained = conn.execute(
        """SELECT 1 FROM clinical_facts f JOIN clinical_rows r USING (source_row_id)
           JOIN clinical_sources s ON s.source_id=f.source_id
           WHERE f.fact_id=? AND f.source_kind=? AND f.source_id=?
             AND s.source_date='2026-09-24' AND r.table_name='cda.observation'
             AND json_extract(r.row_json, '$.data_source')='CTDC'
             AND json_extract(r.row_json, '$.subject_id')=?
             AND lower(json_extract(r.row_json, '$.vital_status'))=?""",
        (fact_id, HISTORY_KIND, f"{HISTORY_KIND}:{source}", decision["ctdc_subject_id"],
         value.casefold()),
    ).fetchone()
    if not retained:
        raise ValueError(f"Unexpected historical CTDC status for {subject}")
    return fact_id


def _retain_treatment_history(conn, previous, events, stable_id):
    """Restore linked CTDC rows without selecting a participant-level therapy."""
    seen = set()
    for event in events:
        subject = event["subject"]
        source = "cda:" + subject.split(":")[0]
        active = conn.execute(
            """SELECT 1 FROM clinical_facts f JOIN clinical_rows r USING (source_row_id)
               WHERE f.subject_key=? AND f.source_id=? AND f.source_kind='cda'
                 AND r.table_name='cda.observation'
                 AND json_extract(r.row_json, '$.data_source')='CTDC'
                 AND json_extract(r.row_json, '$.subject_id')=? LIMIT 1""",
            (subject, source, event["ctdc_subject_id"]),
        ).fetchone()
        current = conn.execute(
            """SELECT 1 FROM clinical_facts WHERE subject_key=? AND source_kind!=?
               AND concept IN ('treatment_type','therapeutic_agent','treatment_anatomic_site')
               LIMIT 1""", (subject, HISTORY_KIND),
        ).fetchone()
        if not active or current:
            raise ValueError(f"Changed December CTDC treatment evidence for {subject}")
        row_ids = set()
        for concept, evidence in event["fields"].items():
            decision = dict(subject=subject, concept=concept, historical_source_id=source,
                            retained_evidence=dict(evidence, row_sha256=event["row_sha256"]))
            fact_id = _recover_observation(conn, previous, decision, stable_id)
            row = conn.execute(
                """SELECT r.source_row_id, r.row_json FROM clinical_facts f
                   JOIN clinical_rows r USING (source_row_id)
                   JOIN clinical_sources s ON s.source_id=f.source_id
                   WHERE f.fact_id=? AND f.source_kind=? AND f.source_id=?
                     AND s.source_date='2026-09-24' AND r.table_name='cda.treatment'""",
                (fact_id, HISTORY_KIND, f"{HISTORY_KIND}:{source}"),
            ).fetchone()
            if not row:
                raise ValueError(f"Unexpected CTDC treatment source for {subject}")
            row_ids.add(row[0])
            record = json.loads(row[1])
        if len(row_ids) != 1 or seen.intersection(row_ids):
            raise ValueError(f"Invalid CTDC treatment linkage for {subject}")
        fields = {k for k in ("treatment_type", "therapeutic_agent", "treatment_anatomic_site")
                  if record.get(k)}
        if (record["data_source"] != "CTDC" or record["subject_id"] != event["ctdc_subject_id"]
                or fields != set(event["fields"])):
            raise ValueError(f"Incomplete CTDC treatment evidence for {subject}")
        seen.update(row_ids)
    return len(seen)


EVENT_FIELDS = {"age_at_observation", "year_of_observation", "therapeutic_agent",
                "treatment_type", "treatment_anatomic_site"}


def _replacement_evidence(conn, subject, concept):
    """Bind the linked records, ignoring SQL order and generated fact IDs."""
    rows = conn.execute(
        """SELECT f.fact_id, f.value_normalized, f.unit, f.source_kind,
                  r.row_json, r.table_name FROM clinical_facts f JOIN clinical_rows r USING(source_row_id)
           WHERE f.subject_key=? AND f.concept=? AND f.qc_excluded=0
             AND f.source_kind!=? ORDER BY f.fact_id""", (subject, concept, HISTORY_KIND),
    )
    evidence = []
    choices = {}
    for row in rows:
        if row["source_kind"] != "cda":
            raise ValueError(f"Changed source for {subject}/{concept}")
        record = json.loads(row["row_json"])
        if row["table_name"] == "cda.subject":
            # The embedded observation and treatment tables contain display indices.
            record = {k: record.get(k) for k in ("subject_id", concept)}
        linked = [row["table_name"], row["value_normalized"], row["unit"], record]
        evidence.append(json.dumps(linked, sort_keys=True, separators=(",", ":")))
        choices.setdefault(row["value_normalized"], row["fact_id"])
    digest = hashlib.sha256("\n".join(sorted(evidence)).encode()).hexdigest()
    return digest, choices


def _review_replacements(conn, previous, decisions, resolutions, stable_id):
    accepted = events = 0
    history = set()
    for item in decisions:
        subject, concept = key = item["subject"], item["concept"]
        digest, choices = _replacement_evidence(conn, *key)
        if (key in resolutions or digest != item["evidence_sha256"]
                or item["candidate_value"].casefold() not in choices):
            raise ValueError(f"Changed replacement evidence for {subject}/{concept}")
        action = item["disposition"]
        if action == "event_only":
            if concept not in EVENT_FIELDS or len(choices) < 2:
                raise ValueError(f"Invalid event-only decision for {subject}/{concept}")
            resolutions[key] = None
            events += 1
        elif action == "approve":
            value = item["candidate_value"]
            if len(choices) != 1:
                raise ValueError(f"Ambiguous replacement for {subject}/{concept}")
            resolutions[key] = choices[value.casefold()], value
            accepted += 1
        elif action == "hold" and concept == "morphology":
            value = item["previous_value"]
            winner = choices.get(value.casefold())
            if winner is None:
                if item["retained_evidence"]["value_normalized"] != value.casefold():
                    raise ValueError(f"Changed retained morphology for {subject}")
                winner = _recover_observation(conn, previous, item, stable_id)
                history.add(winner)
            resolutions[key] = winner, value
        else:
            raise ValueError(f"Invalid replacement decision for {subject}/{concept}")
        for evidence in item.get("event_history", []):
            if action != "event_only":
                raise ValueError(f"Unexpected event history for {subject}/{concept}")
            decision = dict(item, retained_evidence=evidence)
            history.add(_recover_observation(conn, previous, decision, stable_id))
    return accepted, events, len(history)


def _regimen_components(value):
    # Normalize delimiters inside one reported regimen, never across events.
    return tuple(sorted(part.strip() for part in value.replace(" + ", ",").split(",")))


def _review_evidence_only(conn, previous, review, resolutions, stable_id):
    """Keep prior labels as dated evidence without contributing summary candidates."""
    history = set()
    seen = set()
    for item in review.get("evidence_only", []):
        subject, concept = key = item["subject"], item["concept"]
        digest, choices = _replacement_evidence(conn, *key)
        if key in seen or key in resolutions or digest != item["evidence_sha256"]:
            raise ValueError(f"Changed December evidence for {key}")
        seen.add(key)
        if concept == "observed_anatomic_site":
            if set(choices) != {"colon", "intestine"} or item["summary"]:
                raise ValueError(f"Changed site evidence for {subject}")
            continue
        value = item["summary"]
        if (concept not in {"primary_diagnosis", "therapeutic_agent", "treatment_type"}
                or value.casefold() not in choices):
            raise ValueError(f"Changed evidence-only summary for {key}")
        resolutions[key] = choices[value.casefold()], value
        if item["group"] == "regimen formatting":
            current = {_regimen_components(label) for label in choices}
            if (concept != "therapeutic_agent" or not item.get("format_only")
                    or any(_regimen_components(label) not in current for label in item["format_only"])):
                raise ValueError(f"Invalid regimen decision for {subject}")
            continue
        if not item.get("history"):
            raise ValueError(f"Missing September evidence for {key}")
        for evidence in item["history"]:
            if evidence["value_normalized"] in choices:
                raise ValueError(f"Retained label is current for {key}")
            record = dict(item, retained_evidence=evidence)
            fact_id = _recover_observation(conn, previous, record, stable_id)
            row = conn.execute(
                """SELECT f.provenance_json, s.source_date, f.source_kind
                   FROM clinical_facts f JOIN clinical_sources s USING(source_id)
                   WHERE f.fact_id=?""", (fact_id,)
            ).fetchone()
            if row["source_kind"] != HISTORY_KIND or row["source_date"] != "2026-09-24":
                raise ValueError(f"Unexpected evidence history for {key}")
            provenance = json.loads(row["provenance_json"])
            provenance["evidence_only"] = item["group"]
            conn.execute("UPDATE clinical_facts SET provenance_json=? WHERE fact_id=?",
                         (json.dumps(provenance, sort_keys=True), fact_id))
            history.add(fact_id)
    return len(seen), len(history)


def _hold_competing_stages(conn, items, resolutions):
    for item in items:
        key = item["subject"], "stage"
        digest, _ = _replacement_evidence(conn, *key)
        if key in resolutions or digest != item["evidence_sha256"]:
            raise ValueError(f"Changed stage conflict for {key}")
        rows = conn.execute(
            """SELECT f.fact_id, f.value_resolved, r.row_json, f.provenance_json
               FROM clinical_facts f JOIN clinical_rows r USING(source_row_id)
               WHERE f.subject_key=? AND f.concept=? AND f.source_kind='cda' AND f.qc_excluded=0""",
            key,
        ).fetchall()
        sources = {json.loads(r["row_json"])["data_source"]: r for r in rows}
        if (len(rows) != 2 or set(sources) != {"GDC", "PDC"}
                or item["GDC_pathologic_stage"] == item["PDC_pathologic_stage"]
                or any(not item[s + "_case"] or sources[s]["value_resolved"] !=
                       item[s + "_pathologic_stage"] for s in sources)):
            raise ValueError(f"Invalid stage conflict for {key}")
        for source, row in sources.items():
            provenance = json.loads(row["provenance_json"])
            provenance["stage_review"] = dict(item, source=source, disposition="hold",
                                               field="ajcc_pathologic_stage")
            conn.execute("UPDATE clinical_facts SET provenance_json=? WHERE fact_id=?",
                         (json.dumps(provenance, sort_keys=True), row["fact_id"]))
        resolutions[key] = sources["GDC"]["fact_id"], item["GDC_pathologic_stage"]


def _review_single_additions(conn, items, resolutions):
    """Bind each decision to the complete unordered observation set."""
    allowed = {
        "approve": {"species", "race", "ethnicity", "grade", "morphology"},
        "hold": {"morphology", "sex_at_birth"},
        "enrollment": {"age_at_observation"},
        "event_only": {"therapeutic_agent", "treatment_type", "treatment_anatomic_site",
                       "resection_anatomic_site"},
    }
    accepted = events = 0
    for item in items:
        subject, concept = key = item["subject"], item["concept"]
        digest, choices = _replacement_evidence(conn, *key)
        action, value = item["disposition"], item["value"]
        if (key in resolutions or concept not in allowed.get(action, ())
                or digest != item["evidence_sha256"] or set(choices) != {value.casefold()}):
            raise ValueError(f"Changed single addition for {subject}/{concept}")
        attribution = {k: v for k, v in item.items() if k not in
                       {"subject", "concept", "evidence_sha256", "ctdc_procedures"}}
        # Record the review on each supporting fact. Keep original CDA rows intact.
        for row in conn.execute(
            """SELECT fact_id, provenance_json FROM clinical_facts WHERE subject_key=?
               AND concept=? AND source_kind='cda' AND qc_excluded=0""", key
        ).fetchall():
            provenance = json.loads(row["provenance_json"])
            provenance["addition_review"] = attribution
            conn.execute("UPDATE clinical_facts SET provenance_json=? WHERE fact_id=?",
                         (json.dumps(provenance, sort_keys=True, separators=(",", ":")), row["fact_id"]))
        if action == "approve":
            resolutions[key] = choices[value.casefold()], value
            accepted += 1
        else:
            resolutions[key] = None
            events += int(action != "hold")
    return accepted, events


def _review_cmb_years(conn, items, resolutions):
    """Keep normalized radiology dates and competing years on their IDC observations."""
    for item in items:
        subject = item["subject"]
        key = subject, "year_of_observation"
        digest, choices = _replacement_evidence(conn, *key)
        radiology = set(item["radiology_years"])
        slides = set(item["slide_years"])
        if (key in resolutions or not subject.startswith("cmb") or not choices
                or digest != item["evidence_sha256"] or set(choices) != radiology | slides
                or (not radiology and len(choices) < 2)):
            raise ValueError(f"Changed CMB year evidence for {subject}")
        for row in conn.execute(
            """SELECT r.row_json, r.table_name, f.unit FROM clinical_facts f
               JOIN clinical_rows r USING(source_row_id)
               WHERE f.subject_key=? AND f.concept=? AND f.qc_excluded=0 AND f.source_kind='cda'""",
            key,
        ):
            if (row["table_name"] != "cda.observation" or row["unit"] != "year"
                    or json.loads(row["row_json"])["data_source"] != "IDC"):
                raise ValueError(f"Invalid IDC year source for {subject}")
        resolutions[key] = None
    return len(items)


def _review_stage_additions(conn, items, resolutions):
    approved = 0
    for item in items:
        subject = item["subject"]
        key = subject, "stage"
        digest, choices = _replacement_evidence(conn, *key)
        value = item["value"]
        if (key in resolutions or digest != item["evidence_sha256"]
                or set(choices) != {value.casefold()}):
            raise ValueError(f"Changed stage evidence for {subject}")
        fact_id = choices[value.casefold()]
        row = conn.execute(
            """SELECT f.provenance_json, r.row_json FROM clinical_facts f
               JOIN clinical_rows r USING(source_row_id) WHERE f.fact_id=?""", (fact_id,)
        ).fetchone()
        record = json.loads(row["row_json"])
        field = {"PDC": "ajcc_pathologic_stage", "CTDC": "stage_of_disease"}.get(record["data_source"])
        hold = subject.startswith("cmbmml:")
        if (not field or item["field"] != field or item["source"] != record["data_source"]
                or record["stage"] != value or not record.get("diagnosis")
                or not item["study_or_case"] or not item["diagnosis_id"]
                or item["disposition"] != ("hold" if hold else "approve")):
            raise ValueError(f"Invalid stage attribution for {subject}")
        provenance = json.loads(row["provenance_json"])
        provenance["stage_review"] = {k: item[k] for k in
                                      ("source", "field", "study_or_case", "diagnosis_id", "disposition")}
        conn.execute("UPDATE clinical_facts SET provenance_json=? WHERE fact_id=?",
                     (json.dumps(provenance, sort_keys=True, separators=(",", ":")), fact_id))
        resolutions[key] = None if hold else (fact_id, value)
        approved += int(not hold)
    return approved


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
        treatment_rows = _retain_treatment_history(
            conn, previous, review.get("historical_treatments", []), stable_id
        )
        approved = 0
        historical = 0
        for decision in review["decisions"]:
            subject, concept = key = decision["subject"], decision["concept"]
            if key in resolutions:
                raise ValueError(f"Duplicate December CDA decision for {subject}/{concept}")
            if decision["disposition"] == "retain_missing_ctdc_status":
                retained_id = _retain_missing_ctdc_status(conn, previous, decision, stable_id)
                resolutions[key] = (retained_id, decision["previous_value"])
                historical += 1
                continue
            candidates = decision["candidate_evidence"]
            if not candidates or not all(
                _fact_matches(conn, subject, concept, item["fact_id"], item)
                for item in candidates
            ):
                raise ValueError(f"Changed December CDA candidate evidence for {subject}/{concept}")
            if decision["disposition"] == "approve":
                approved += 1
                resolutions[key] = (candidates[0]["fact_id"], decision["candidate_value"])
            elif decision["disposition"] == "hold":
                retained_id = _recover_observation(conn, previous, decision, stable_id)
                historical += retained_id != decision["retained_evidence"]["fact_id"]
                resolutions[key] = (retained_id, decision["previous_value"])
            else:
                raise ValueError(f"Unknown December CDA disposition for {subject}/{concept}")
        accepted, events, recovered = _review_replacements(
            conn, previous, review.get("replacements", []), resolutions, stable_id
        )
        for item in review.get("competing_additions", []):
            key = item["subject"], item["concept"]
            digest, choices = _replacement_evidence(conn, *key)
            if (key in resolutions or key[1] not in EVENT_FIELDS or len(choices) < 2
                    or digest != item["evidence_sha256"]):
                raise ValueError(f"Changed competing CDA observations for {key}")
            resolutions[key] = None
            events += 1
        events += _review_cmb_years(conn, review.get("cmb_observation_years", []), resolutions)
        approved += _review_stage_additions(conn, review.get("stage_additions", []), resolutions)
        single_approved, single_events = _review_single_additions(
            conn, review.get("single_additions", []), resolutions
        )
        events += single_events
        approved += accepted + single_approved
        evidence_count, archived = _review_evidence_only(
            conn, previous, review, resolutions, stable_id
        )
        _hold_competing_stages(conn, review.get("stage_conflict_holds", []), resolutions)
        historical += recovered + archived
    finally:
        if previous is not None:
            previous.close()
    return resolutions, {
        "approved": approved,
        "held": len(resolutions) - approved - events - sum(
            x["concept"] != "observed_anatomic_site" for x in review.get("evidence_only", [])
        ),
        "evidence_only": evidence_count,
        "event_only": events,
        "historical_observations": historical,
        "historical_treatment_rows": treatment_rows,
        "review_manifest_sha256": hashlib.sha256(raw).hexdigest(),
        "reviewed_source_report_digest": review["reviewed_source_report_digest"],
    }
