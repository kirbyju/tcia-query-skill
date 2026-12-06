"""Verify current Breast-Diagnosis image series against its TCIA release manifest."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from urllib.parse import urlencode, urlsplit
from urllib.request import urlopen

try:
    from tcia_dicom_source_scope import name_key, parse_tcia_manifest
except ImportError:
    from scripts.tcia_dicom_source_scope import name_key, parse_tcia_manifest

SHORT_TITLE = "BREAST-DIAGNOSIS"
IDC_COLLECTION = "breast_diagnosis"
SCHEMA = """
CREATE TABLE current_collection_dicom_series (
    series_uid TEXT PRIMARY KEY,
    participant_id TEXT NOT NULL,
    study_uid TEXT NOT NULL,
    modality TEXT NOT NULL,
    instance_count INTEGER NOT NULL,
    size_bytes INTEGER,
    provider TEXT NOT NULL CHECK(provider IN ('IDC', 'NBIA')),
    source_version TEXT NOT NULL,
    source_doi TEXT NOT NULL,
    license_label TEXT NOT NULL,
    manifest_url TEXT NOT NULL,
    manifest_sha256 TEXT NOT NULL
) WITHOUT ROWID;
CREATE INDEX idx_current_collection_dicom_participant
    ON current_collection_dicom_series(participant_id, modality);
"""


def fetch_public_metadata(url: str) -> bytes:
    with urlopen(url, timeout=25) as response:
        data = response.read(4 * 1024 * 1024 + 1)
    if len(data) > 4 * 1024 * 1024:
        raise ValueError("Breast-Diagnosis metadata response exceeds byte limit")
    return data


def resolve_current_series(snapshot_db, index_frame, idc_version, *, fetch=fetch_public_metadata):
    """Use IDC only when it indexes every current UID in the source Collection."""
    with closing(sqlite3.connect(f"file:{snapshot_db}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        if not conn.execute(
            "SELECT 1 FROM agent_datasets WHERE dataset_type='Collection' "
            "AND upper(short_title)=? AND hidden=0", (SHORT_TITLE,)
        ).fetchone():
            return []
        downloads = conn.execute(
            """
            SELECT d.download_url, d.series, d.license_label, a.doi,
                   a.current_version_number
            FROM agent_current_downloads d
            JOIN agent_dataset_access_summary a USING(short_title, dataset_type)
            WHERE upper(d.short_title)=? AND d.dataset_type='Collection'
              AND d.hidden=0 AND d.access_level='open' AND d.controlled_access=0
              AND upper(d.file_types) LIKE '%DICOM%'
            """, (SHORT_TITLE,)
        ).fetchall()
    if len(downloads) != 1:
        raise ValueError("Expected one public current Breast-Diagnosis DICOM download")
    download = downloads[0]
    manifest_url = download["download_url"]
    url = urlsplit(manifest_url)
    if (url.scheme != "https" or url.netloc not in {
        "www.cancerimagingarchive.net", "cancerimagingarchive.net"
    } or not url.path.casefold().endswith(".tcia") or url.query or url.fragment):
        raise ValueError("Unexpected Breast-Diagnosis manifest URL")
    manifest = fetch(manifest_url)
    uids = set(parse_tcia_manifest(manifest))
    if len(uids) != int(download["series"] or 0):
        raise ValueError("Breast-Diagnosis manifest and catalog series totals disagree")

    idc_rows = index_frame.loc[
        (index_frame["collection_id"] == IDC_COLLECTION)
        & index_frame["analysis_result_id"].fillna("").eq("")
        & index_frame["SeriesInstanceUID"].isin(uids)
    ]
    if set(idc_rows["SeriesInstanceUID"]) == uids:
        provider, source_version = "IDC", idc_version
        candidates = idc_rows.to_dict("records")
    else:
        provider, source_version = "NBIA", str(download["current_version_number"])
        endpoint = "https://nbia.cancerimagingarchive.net/nbia-api/services/v4/getSeries?"
        response = json.loads(fetch(endpoint + urlencode({"Collection": "Breast-Diagnosis"})))
        if not isinstance(response, list):
            raise ValueError("Unexpected NBIA series metadata response")
        candidates = [
            row for row in response
            if row.get("SeriesInstanceUID") in uids
            and name_key(row.get("Collection") or "") == name_key(SHORT_TITLE)
            and str(row.get("ThirdPartyAnalysis")).casefold() == "no"
        ]
    if len(candidates) != len(uids) or {row["SeriesInstanceUID"] for row in candidates} != uids:
        raise ValueError("Incomplete or ambiguous Breast-Diagnosis current series metadata")

    rows = []
    manifest_hash = hashlib.sha256(manifest).hexdigest()
    for row in candidates:
        uid, patient, study, modality = (
            row[k] for k in ("SeriesInstanceUID", "PatientID", "StudyInstanceUID", "Modality")
        )
        count = row.get("ImageCount" if provider == "NBIA" else "instanceCount")
        if (not isinstance(patient, str) or not patient.strip()
                or not isinstance(study, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", study)
                or not isinstance(modality, str) or not modality or modality == "SR"
                or not isinstance(count, int) or count < 1):
            raise ValueError("Incomplete Breast-Diagnosis current image series metadata")
        size = row.get("FileSize") if provider == "NBIA" else None
        rows.append((
            uid, patient.strip(), study, modality, count,
            size if isinstance(size, int) and size >= 0 else None,
            provider, source_version, download["doi"], download["license_label"],
            manifest_url, manifest_hash,
        ))
    return sorted(rows)
