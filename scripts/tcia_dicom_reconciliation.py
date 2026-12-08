"""Reconcile public NBIA series against a pinned IDC index and TCIA release metadata."""
from __future__ import annotations

import hashlib
import logging
import sqlite3
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

try:
    from tcia_current_collection_dicom import fetch_public_metadata, fetch_public_nbia, is_public_manifest
    from tcia_nbia_public_inventory import inventory, public_row
except ImportError:
    from scripts.tcia_current_collection_dicom import fetch_public_metadata, fetch_public_nbia, is_public_manifest
    from scripts.tcia_nbia_public_inventory import inventory, public_row

LOG = logging.getLogger(__name__)


def doi_key(value):
    value = str(value or "").strip().casefold()
    for prefix in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/"):
        value = value.removeprefix(prefix)
    return value if value.startswith("10.") and "/" in value else ""


def license_key(value):
    url = urlsplit(str(value or "").strip().lower())
    return (url.hostname, url.path.rstrip("/")) if url.hostname else None


def load_release_scopes(snapshot):
    scopes = defaultdict(dict)
    with closing(sqlite3.connect(f"file:{snapshot}?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        for row in db.execute("""
            SELECT d.dataset_type, d.short_title, d.download_url, d.license_url, d.license_label,
                   d.access_level, d.series, a.doi, a.current_version_number
            FROM agent_current_downloads d
            JOIN agent_dataset_access_summary a USING(dataset_type,short_title)
            WHERE d.hidden=0 AND d.controlled_access=0
              AND d.access_level IN ('open','public','open_noncommercial')
              AND d.download_method='dicom_manifest'
        """):
            doi = doi_key(row["doi"])
            if doi:
                scope = (row["dataset_type"], row["short_title"])
                scopes[doi].setdefault(scope, []).append(dict(row))
    return scopes


def prior_editions(path):
    """Carry only a previously published exact edition, scoped by its release DOI."""
    editions = defaultdict(dict)
    if not path or not Path(path).is_file():
        return editions
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "current_collection_dicom_series" in tables:
            query = "SELECT * FROM current_collection_dicom_series"
        elif {"public_dicom_manifest_series", "public_dicom_manifest_scopes"} <= tables:
            query = """SELECT s.* FROM public_dicom_manifest_series s
                       JOIN public_dicom_manifest_scopes r USING(dataset_type,short_title)
                       WHERE r.verified=1 AND s.manifest_url<>''"""
        else:
            return editions
        db.row_factory = sqlite3.Row
        for row in db.execute(query):
            if row["manifest_url"] and row["manifest_sha256"]:
                editions[doi_key(row["source_doi"])][row["series_uid"]] = dict(row)
    return editions


def eligible_release(row, scopes, prior=None):
    doi = doi_key(row.get("DataDescriptionURI"))
    matching = scopes.get(doi, {})
    if len(matching) != 1 or not public_row(row):
        return None
    scope, downloads = next(iter(matching.items()))
    expected = "yes" if scope[0] == "Analysis Result" else "no"
    if str(row.get("ThirdPartyAnalysis")).casefold() != expected:
        return None
    uri = license_key(row.get("LicenseURI"))
    # A previously published exact manifest can supply the license when NBIA
    # omits it. An explicit provider license conflict remains ineligible.
    matching_downloads = [
        d for d in downloads
        if (uri and uri == license_key(d["license_url"]))
        or (not row.get("LicenseURI") and prior
            and d["download_url"] == prior["manifest_url"]
            and d["license_label"] == prior["license_label"]
            and license_key(d["license_url"]))
    ]
    access = {d["access_level"] for d in matching_downloads}
    if len(access) != 1:
        return None
    return scope, matching_downloads, next(iter(access))


def reconcile(snapshot, index_frame, idc_version, cache_dir, baseline=None,
              *, observe=inventory, verify=fetch_public_nbia, fetch_manifest=fetch_public_metadata):
    scopes = load_release_scopes(snapshot)
    editions = prior_editions(baseline)
    idc_uids = set(index_frame["SeriesInstanceUID"])
    routes = {}
    edition_status = {}
    for doi, prior in editions.items():
        for scope, downloads in scopes.get(doi, {}).items():
            active = {d["download_url"] for d in downloads}
            pins = {(r["manifest_url"], r["manifest_sha256"]) for r in prior.values()}
            if {url for url, _ in pins} != active:
                raise ValueError(f"Current DICOM edition downloads changed for {scope[1]}")
            for url, digest in sorted(pins):
                if hashlib.sha256(fetch_manifest(url)).hexdigest() != digest:
                    raise ValueError(f"Current DICOM edition manifest changed for {scope[1]}")
            edition_status[scope] = 1
    def select(observation):
        collection, records, reused = observation
        selected = []
        unassigned = 0
        for row in records:
            uid = row["SeriesInstanceUID"]
            doi = doi_key(row.get("DataDescriptionURI"))
            if uid in idc_uids and uid not in editions.get(doi, {}):
                continue
            if eligible_release(row, scopes, editions.get(doi, {}).get(uid)):
                selected.append(row)
            else:
                unassigned += 1
        # Cached checksums do not establish live visibility, license or DOI linkage.
        # Recheck only the series eligible to enter the candidate; IDC-only rows
        # and unmatched historical NBIA observations need no metadata refresh.
        if reused and selected:
            expected = {r["SeriesInstanceUID"] for r in selected}
            try:
                live = verify(sorted(expected))
            except (OSError, ValueError):
                LOG.warning("Could not refresh routed public series for %s", collection)
                return [], reused, unassigned
            selected = [r for r in live if r.get("Collection") == collection
                        and r.get("SeriesInstanceUID") in expected]
        return selected, reused, unassigned

    def verified_observations():
        # Bound pending collections so large inventories are not all held in memory.
        pending = deque()
        with ThreadPoolExecutor(max_workers=4) as pool:
            for observation in observe(cache_dir):
                pending.append(pool.submit(select, observation))
                if len(pending) == 4:
                    yield pending.popleft().result()
            while pending:
                yield pending.popleft().result()

    observed = reused_count = unassigned = 0
    for selected, reused, missing_membership in verified_observations():
        observed += 1
        reused_count += int(reused)
        unassigned += missing_membership
        for row in selected:
            uid = row["SeriesInstanceUID"]
            doi = doi_key(row["DataDescriptionURI"])
            previous = editions.get(doi, {}).get(uid)
            match = eligible_release(row, scopes, previous)
            if not match:
                continue
            (kind, title), downloads, access = match
            pin = previous if previous and any(
                d["download_url"] == previous["manifest_url"]
                and is_public_manifest(d["download_url"]) for d in downloads
            ) else None
            if (kind, title) in edition_status and not pin:
                continue
            if uid in idc_uids and not pin:
                continue
            provider = "IDC" if uid in idc_uids else "NBIA"
            try:
                count = int(row["ImageCount"])
                if count < 1:
                    continue
            except (ValueError, TypeError, KeyError):
                continue
            size = str(row.get("FileSize") or "")
            entry = (
                uid, row["PatientID"], row["StudyInstanceUID"], row["Modality"], count,
                int(size) if size.isdecimal() else None,
                provider, idc_version if provider == "IDC" else str(downloads[0]["current_version_number"] or ""),
                downloads[0]["doi"], downloads[0]["license_label"],
                pin["manifest_url"] if pin else "", pin["manifest_sha256"] if pin else "",
                kind, title, row["Collection"], access,
            )
            key = (kind, title, uid)
            if key in routes and routes[key] != entry:
                raise ValueError("Conflicting NBIA provenance for the same release series")
            routes[key] = entry
    # Any incomplete prior edition is a release blocker. Partial data must not
    # silently restore retired IDC series or reinterpret a pinned edition.
    for doi, prior in editions.items():
        for scope, downloads in scopes.get(doi, {}).items():
            active_urls = {d["download_url"] for d in downloads}
            active = {uid for uid, row in prior.items() if row["manifest_url"] in active_urls}
            if active and not all((*scope, uid) in routes for uid in active):
                raise ValueError(f"Incomplete previously published current DICOM edition for {scope[1]}")
            if active:
                edition_status[scope] = 1
    for kind, title, _ in routes:
        edition_status.setdefault((kind, title), 2)
    LOG.info("NBIA observations: %d collections, %d caches reused, %d unassigned observations, %d routes",
             observed, reused_count, unassigned, len(routes))
    return sorted(routes.values()), edition_status
