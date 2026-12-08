"""Resolve current public TCIA DICOM manifests against verified provider metadata."""
from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
import warnings
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from urllib.parse import urlsplit
from urllib.request import urlopen

try:
    from tcia_dicom_source_scope import fetch_nbia_series, name_key, parse_tcia_manifest
except ImportError:
    from scripts.tcia_dicom_source_scope import fetch_nbia_series, name_key, parse_tcia_manifest

OPEN_LEVELS = {"open", "public", "open_noncommercial"}
LOGGER = logging.getLogger(__name__)
SCHEMA = """
CREATE TABLE public_dicom_manifest_scopes (
    dataset_type TEXT NOT NULL,
    short_title TEXT NOT NULL,
    -- 1 is a previously verified complete edition; 2 is a provider supplement.
    verified INTEGER NOT NULL CHECK(verified IN (0, 1, 2)),
    PRIMARY KEY(dataset_type, short_title)
) WITHOUT ROWID;
CREATE TABLE public_dicom_manifest_series (
    series_uid TEXT NOT NULL,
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
    manifest_sha256 TEXT NOT NULL,
    dataset_type TEXT NOT NULL,
    short_title TEXT NOT NULL,
    collection_id TEXT NOT NULL,
    access_level TEXT NOT NULL,
    PRIMARY KEY(dataset_type, short_title, series_uid)
) WITHOUT ROWID;
CREATE INDEX idx_public_dicom_manifest_participant
    ON public_dicom_manifest_series(dataset_type, short_title, participant_id, modality);
CREATE INDEX idx_public_dicom_manifest_url
    ON public_dicom_manifest_series(manifest_url);
"""
TABLE = "public_dicom_manifest_series"
INSERT = f"INSERT INTO {TABLE} VALUES ({','.join('?' for _ in range(16))})"


def is_public_manifest(url: str) -> bool:
    parsed = urlsplit(url)
    return (parsed.scheme == "https"
            and parsed.netloc in {"www.cancerimagingarchive.net", "cancerimagingarchive.net"}
            and not parsed.query and not parsed.fragment
            and parsed.path.casefold().endswith(".tcia"))


def fetch_public_metadata(url: str) -> bytes:
    limit = 16 * 1024 * 1024
    with urlopen(url, timeout=25) as response:
        if not is_public_manifest(response.geturl()):
            raise ValueError("Manifest redirected outside the approved TCIA host")
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("TCIA manifest exceeds byte limit")
    return data


def fetch_public_nbia(uids):
    rows, _ = fetch_nbia_series(uids, timeout=25, max_bytes=8 * 1024 * 1024, full_metadata=True)
    return rows


def resolve_current_series(snapshot_db, index_frame, idc_version, *,
                           fetch=fetch_public_metadata, fetch_nbia=fetch_public_nbia,
                           scope_status=None):
    """Publish a dataset route only when all its current manifests reconcile."""
    with closing(sqlite3.connect(f"file:{snapshot_db}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='agent_current_downloads'"
        ).fetchone():
            return []
        downloads = conn.execute(
            """
            SELECT d.dataset_type, d.short_title, d.download_url, d.series,
                   d.license_label, d.access_level, a.doi, a.current_version_number
            FROM agent_current_downloads d
            JOIN agent_dataset_access_summary a USING(short_title, dataset_type)
            WHERE d.hidden=0 AND d.controlled_access=0
              AND d.access_level IN ('open', 'public', 'open_noncommercial')
              AND upper(d.file_types) LIKE '%DICOM%'
            ORDER BY d.dataset_type, d.short_title, d.download_url
            """
        ).fetchall()

    selections = defaultdict(list)
    failed = set()
    requested = set()
    manifests = [row for row in downloads if is_public_manifest(row["download_url"] or "")]

    def read_manifest(download):
        try:
            manifest = fetch(download["download_url"])
            uids = parse_tcia_manifest(manifest)
            if download["series"] and len(uids) != int(download["series"]):
                raise ValueError("Manifest and catalog series totals disagree")
        except (OSError, ValueError):
            return None
        return download, hashlib.sha256(manifest).hexdigest(), uids

    with ThreadPoolExecutor(max_workers=6) as pool:
        for download, selection in zip(manifests, pool.map(read_manifest, manifests)):
            scope = (download["dataset_type"], download["short_title"])
            if selection is None:
                failed.add(scope)
            else:
                selections[scope].append(selection)
                requested.update(selection[2])
    LOGGER.info("Read %d public DICOM manifests across %d dataset scopes",
                sum(map(len, selections.values())), len(selections))

    idc = defaultdict(list)
    for row in index_frame.loc[index_frame["SeriesInstanceUID"].isin(requested)].to_dict("records"):
        idc[row["SeriesInstanceUID"]].append(row)

    def resolve_scope(entry):
        scope, downloads = entry
        try:
            resolved = {}
            for download, digest, uids in downloads:
                for row in resolve_manifest(scope, download, digest, uids, idc, idc_version, fetch_nbia):
                    previous = resolved.setdefault(row[0], row)
                    if previous != row:
                        raise ValueError("Series belongs to conflicting current manifests")
            return list(resolved.values())
        except (OSError, ValueError, KeyError, TypeError):
            return None

    rows = []
    ready = [(scope, values) for scope, values in selections.items() if scope not in failed]
    with ThreadPoolExecutor(max_workers=4) as pool:
        for (scope, _), result in zip(ready, pool.map(resolve_scope, ready)):
            if result is None:
                failed.add(scope)
            else:
                rows.extend(result)
    LOGGER.info("Verified %d manifest series; %d dataset scopes remain unresolved", len(rows), len(failed))
    for kind, title in sorted(failed):
        warnings.warn(f"Current public DICOM manifests could not be verified for {kind}/{title}")
    if scope_status is not None:
        scope_status.update({scope: int(scope not in failed) for scope in selections.keys() | failed})
    return sorted(rows)


def resolve_manifest(scope, download, digest, uids, idc, idc_version, fetch_nbia):
    kind, title = scope
    direct = kind == "Collection"
    matched = {}
    for uid in uids:
        candidates = []
        for row in idc.get(uid, ()):
            result = str(row.get("analysis_result_id")).casefold()
            if direct:
                if (name_key(str(row["collection_id"])) == name_key(title)
                        and result in {"", "none", "nan", "<na>"}):
                    candidates.append(row)
            elif name_key(result) == name_key(title):
                candidates.append(row)
        if len(candidates) > 1:
            raise ValueError("Ambiguous IDC series")
        if candidates:
            matched[uid] = ("IDC", candidates[0])
    missing = set(uids) - matched.keys()
    if missing:
        for row in fetch_nbia(sorted(missing)):
            uid = row["SeriesInstanceUID"]
            if (uid not in missing or uid in matched
                    or str(row.get("Authorized")) != "1"
                    or str(row["ThirdPartyAnalysis"]).casefold() != ("no" if direct else "yes")
                    or (direct and name_key(row["Collection"]) != name_key(title))):
                raise ValueError("Unverified NBIA series scope or access")
            matched[uid] = ("NBIA", row)
    if matched.keys() != set(uids):
        raise ValueError("Incomplete manifest coverage")

    for uid, (provider, row) in matched.items():
        nbia = provider == "NBIA"
        patient, study, modality = (row[k] for k in ("PatientID", "StudyInstanceUID", "Modality"))
        count = int(row["ImageCount" if nbia else "instanceCount"])
        collection = row["Collection" if nbia else "collection_id"]
        if (not patient.strip() or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", study)
                or not modality.strip() or not collection.strip() or count < 1):
            raise ValueError("Incomplete provider series metadata")
        size = str(row.get("FileSize", "")) if nbia else ""
        yield (
            uid, patient.strip(), study, modality, count, int(size) if size.isdecimal() else None,
            provider, str(download["current_version_number"] or "") if nbia else idc_version,
            download["doi"] or "", download["license_label"] or "",
            download["download_url"], digest, kind, title, collection, download["access_level"],
        )
