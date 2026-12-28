#!/usr/bin/env python3
"""Sample public TCIA source endpoints from the metadata build runner."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import argparse
import csv
import json
import time
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from tcia_dicom_source_scope import download_candidates
from tcia_snapshot import (
    BASE_WORDPRESS_URL, PATHDB_CSV_URL, PUBLICATIONS_URL, RETRYABLE_HTTP_STATUS, USER_AGENT,
)

MANIFEST_HOSTS = {"cancerimagingarchive.net", "www.cancerimagingarchive.net"}
PUBLIC_HOSTS = MANIFEST_HOSTS | {"pathdb.cancerimagingarchive.net"}
SAMPLE_BYTES = 4096
SOCKET_TIMEOUT = 20
RETRY_DELAYS = (15, 45, 90)


def allowed_url(url: str, hosts: set[str]) -> bool:
    parsed = urlsplit(url)
    return (
        parsed.scheme == "https"
        and parsed.hostname in hosts
        and parsed.username is None
        and parsed.password is None
    )


class PublicSourceRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed_url(newurl, PUBLIC_HOSTS):
            raise ValueError("Unsupported source redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def manifest_sample(snapshot: Path) -> str | None:
    if not snapshot.is_file():
        return None
    candidates, _ = download_candidates(snapshot)
    for candidate in candidates:
        url = str(candidate.get("download_url") or "")
        if (
            candidate["idc_routed"]
            and allowed_url(url, MANIFEST_HOSTS)
            and urlsplit(url).path.lower().endswith(".tcia")
        ):
            return url
    return None


def expected_prefix(source: str, data: bytes) -> bool:
    text = data.decode("utf-8-sig", errors="replace").lstrip()
    if source == "wordpress":
        return text.startswith("{") and '"results"' in text
    if source == "pathdb":
        first_line = next(iter(text.splitlines()), "")
        columns = next(csv.reader([first_line]))
        return {"collection", "slide_id"}.issubset(columns)
    if source == "endnote":
        return "<records" in text and "<record>" in text
    return any(line.strip() == "ListOfSeriesToDownload=" for line in text.splitlines())


def probe(source: str, url: str, opener) -> dict:
    headers = {"User-Agent": USER_AGENT}
    if source != "wordpress":
        headers["Range"] = f"bytes=0-{SAMPLE_BYTES - 1}"
    request = Request(url, headers=headers)
    for attempt in range(1, len(RETRY_DELAYS) + 2):
        http_status = None
        retryable = False
        try:
            with opener.open(request, timeout=SOCKET_TIMEOUT) as response:
                http_status = response.status
                data = response.read(SAMPLE_BYTES)
            status = "ok" if expected_prefix(source, data) else "unexpected_format"
        except HTTPError as error:
            http_status = error.code
            error.close()
            status = "http_error"
            retryable = http_status in RETRYABLE_HTTP_STATUS
        except (URLError, OSError, HTTPException) as error:
            reason = error.reason if isinstance(error, URLError) else error
            status = "timeout" if isinstance(reason, TimeoutError) else "network_error"
            retryable = True
        except (ValueError, csv.Error):
            status = "invalid_route"
        if not retryable or attempt > len(RETRY_DELAYS):
            return {"source": source, "status": status, "attempts": attempt, "http_status": http_status}
        delay = RETRY_DELAYS[attempt - 1]
        print(f"{source}: {status} on attempt {attempt}, retrying in {delay}s", flush=True)
        time.sleep(delay)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous-snapshot", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    endpoints = [
        ("wordpress", f"{BASE_WORDPRESS_URL}/collections/?per_page=1&page=1&v=1&include_hidden=1"),
        ("pathdb", PATHDB_CSV_URL),
        ("endnote", PUBLICATIONS_URL),
    ]
    manifest = manifest_sample(args.previous_snapshot)
    if manifest:
        endpoints.append(("dicom_manifest", manifest))

    # Independent backoff schedules keep a multi-source outage bounded.
    with ThreadPoolExecutor(max_workers=len(endpoints)) as pool:
        futures = [pool.submit(probe, source, url, build_opener(PublicSourceRedirects()))
                   for source, url in endpoints]
        results = [future.result() for future in futures]
    if not manifest:
        results.append({"source": "dicom_manifest", "status": "no_previous_sample", "attempts": 0, "http_status": None})
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"probes": results}, indent=2) + "\n", encoding="utf-8")
    blocked = False
    for result in results:
        source, status = result["source"], result["status"]
        message = f"{source}: {status} after {result['attempts']} attempt(s)"
        if result["http_status"] is not None:
            message += f" (HTTP {result['http_status']})"
        if status not in {"ok", "no_previous_sample"}:
            # A retired sample cannot establish an outage of the current manifest set.
            advisory = source == "dicom_manifest" and (
                status in {"invalid_route", "unexpected_format"}
                or (status == "http_error" and result["http_status"] not in RETRYABLE_HTTP_STATUS)
            )
            blocked |= not advisory
            level = "warning" if advisory else "error"
            message = f"::{level} title=TCIA source preflight::{message}"
        print(message, flush=True)
    if blocked:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
