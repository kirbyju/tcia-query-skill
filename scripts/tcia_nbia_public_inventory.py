"""Public NBIA observations and bounded reuse for V2 series reconciliation."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlencode
from urllib.request import Request, urlopen

BASE = "https://nbia.cancerimagingarchive.net/nbia-api/services/v4/"
MAX_AGE = 7 * 24 * 60 * 60
UID = re.compile(r"[0-9]+(?:\.[0-9]+)+")
FIELDS = ("SeriesInstanceUID", "StudyInstanceUID", "PatientID", "Modality", "Collection",
          "ThirdPartyAnalysis", "ImageCount", "FileSize", "LicenseURI", "LicenseName",
          "DataDescriptionURI", "Authorized", "ReleasedStatus")
LOG = logging.getLogger(__name__)


def request(endpoint, values=None, *, post=False):
    data = urlencode(values or {}).encode()
    url = BASE + endpoint + ("?" + data.decode() if data and not post else "")
    with urlopen(Request(url, data if post else None), timeout=35) as response:
        if not response.geturl().startswith(BASE):
            raise ValueError("Unexpected NBIA service origin")
        payload = response.read(128 * 1024 * 1024 + 1)
    if len(payload) > 128 * 1024 * 1024:
        raise ValueError("Oversized NBIA public metadata response")
    return payload


def checksum(collection, fetch=request):
    try:
        value = fetch("getMD5Hierarchy", {"Collection": collection}, post=True).decode().strip().lower()
    except (OSError, ValueError):
        return None
    return value if re.fullmatch(r"[0-9a-f]{32}", value) and value != hashlib.md5(b"").hexdigest() else None


def public_row(row):
    return (
        str(row.get("Authorized")) == "1"
        and str(row.get("ReleasedStatus")).casefold() == "yes"
        and all(UID.fullmatch(str(row.get(field, ""))) for field in ("SeriesInstanceUID", "StudyInstanceUID"))
        and bool(str(row.get("PatientID") or "").strip())
        and bool(str(row.get("Modality") or "").strip())
    )


def normalized_rows(collection, raw):
    if not isinstance(raw, list):
        raise ValueError("Invalid NBIA public series response")
    found = {}
    for row in raw:
        if not isinstance(row, dict) or row.get("Collection") != collection:
            raise ValueError("Out-of-scope NBIA response")
        if not public_row(row):
            continue
        projected = {field: row.get(field) for field in FIELDS}
        previous = found.setdefault(row["SeriesInstanceUID"], projected)
        if previous != projected:
            raise ValueError("Conflicting NBIA series metadata")
    return list(found.values())


def load_collection(collection, cache_dir, *, fetch=request, now=None):
    """Return (rows, reused); checksums never authorize public routing by themselves."""
    now = time.time() if now is None else now
    digest = checksum(collection, fetch)
    key = hashlib.sha256((BASE + collection).encode()).hexdigest()
    path = Path(cache_dir) / (key + ".json")
    if digest and path.is_file():
        try:
            previous = json.loads(path.read_bytes())
            if (previous.get("schema") == 1 and previous.get("collection") == collection
                    and previous.get("digest") == digest
                    and 0 <= now - previous["observed_at"] < MAX_AGE):
                return normalized_rows(collection, previous["rows"]), True
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            LOG.warning("Invalid NBIA cache entry; refreshing collection")
    rows = normalized_rows(collection, json.loads(fetch("getSeries", {"Collection": collection})))
    # Pin both sides of the acquisition so a concurrent update cannot certify a mixed snapshot.
    if digest and digest == checksum(collection, fetch):
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False) as staged:
            staged.write(json.dumps({
                "schema": 1, "collection": collection, "observed_at": now, "digest": digest, "rows": rows,
            }, separators=(",", ":")).encode())
        os.replace(staged.name, path)
    elif digest:
        raise ValueError("NBIA digest changed or became unavailable during acquisition")
    return rows, False


def inventory(cache_dir, *, fetch=request):
    catalog = json.loads(fetch("getCollectionValues"))
    if not isinstance(catalog, list) or not catalog:
        raise ValueError("Empty or invalid NBIA public collection catalog")
    collections = sorted({item["Collection"] for item in catalog})
    if not all(isinstance(name, str) and name.strip() for name in collections):
        raise ValueError("Invalid NBIA collection accession")
    LOG.info("Checking public NBIA metadata for %d collections", len(collections))

    def read(collection):
        try:
            return load_collection(collection, cache_dir, fetch=fetch)
        except (OSError, ValueError, TypeError, KeyError):
            LOG.warning("Could not verify the public NBIA inventory for %s", collection)
            return [], False

    with ThreadPoolExecutor(max_workers=6) as executor:
        for collection, (rows, reused) in zip(collections, executor.map(read, collections)):
            yield collection, rows, reused
