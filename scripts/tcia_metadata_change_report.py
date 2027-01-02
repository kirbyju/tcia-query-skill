#!/usr/bin/env python3
"""Compare newly built TCIA SQLite assets with their published predecessors."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

try:
    from tcia_compact_research import install_comparison_views
except ModuleNotFoundError:
    from scripts.tcia_compact_research import install_comparison_views


@dataclass(frozen=True)
class TableSpec:
    name: str
    keys: tuple[str, ...] = ()
    severity: str = "review"
    where: str = ""
    nonsemantic_columns: tuple[str, ...] = ()
    migration_nonsemantic_columns: tuple[str, ...] = ()


PROFILES = {
    "snapshot": (
        TableSpec("agent_datasets", ("dataset_type", "short_title")),
        TableSpec(
            "agent_current_downloads",
            ("dataset_type", "short_title", "download_id"),
            nonsemantic_columns=("download_row_id",),
        ),
        TableSpec(
            "agent_datacite_dois",
            ("doi",),
            nonsemantic_columns=(
                "citation_count", "view_count", "download_count", "reference_count", "raw_json"
            ),
        ),
        TableSpec("agent_tcia_publications", ("rec_number",)),
        TableSpec("agent_pathdb_slides"),
    ),
    "controlled": (
        TableSpec(
            "controlled_downloads",
            ("short_title", "download_id", "route_system"),
            nonsemantic_columns=("download_row_id",),
        ),
        TableSpec("controlled_files"),
        TableSpec("manifest_rows"),
        TableSpec("metadata_rows"),
        TableSpec("radiology_series"),
    ),
    "clinical": (
        TableSpec("clinical_sources", ("source_id",)),
        TableSpec("clinical_downloads", ("source_id",)),
        TableSpec("clinical_idc_tables", ("collection_id", "table_name")),
        TableSpec("clinical_imaging_subjects"),
        TableSpec("clinical_rows"),
        TableSpec(
            "clinical_facts", ("fact_id",), "high",
            migration_nonsemantic_columns=("source_row_id", "provenance_json"),
        ),
        TableSpec("clinical_subjects", ("subject_key",), "high"),
        TableSpec(
            "clinical_dataset_inferences", ("short_title", "concept")
        ),
        TableSpec("clinical_build_warnings"),
    ),
    "pathology": (
        TableSpec(
            "pathology_downloads", ("short_title", "download_id")
        ),
        TableSpec("pathology_package_files"),
        TableSpec("pathology_file_objects"),
        TableSpec("pathdb_slide_crosswalk"),
        TableSpec("pathology_disparities"),
    ),
    "public": (
        # Snapshot row ordinals are current-build locators, not durable content.
        # Stable download IDs and asset IDs carry release identity.
        TableSpec(
            "public_non_dicom_assets", ("asset_id",), "high",
            nonsemantic_columns=("download_row_id",),
        ),
        TableSpec("public_non_dicom_asset_participants", ("asset_participant_id",), "high"),
        TableSpec("public_non_dicom_crosswalk_decisions", ("decision_id",), "high"),
        TableSpec("public_non_dicom_crosswalk_evidence", ("crosswalk_id",), "high"),
        TableSpec("public_non_dicom_review_issues", ("issue_id",)),
        TableSpec("public_non_dicom_image_metadata", ("asset_id",), "high"),
        TableSpec("public_non_dicom_dataset_metadata_notes", ("note_id",)),
    ),
    "participant": (
        TableSpec("participants", ("participant_key",), "high"),
        TableSpec("participant_identifiers", ("participant_identifier_id",), "high"),
        TableSpec("participant_assets", ("participant_asset_id",), "high"),
        TableSpec("dataset_assets_without_participant_crosswalk", ("dataset_asset_id",)),
        TableSpec("participant_link_issues", ("issue_id",)),
        TableSpec("participant_identity_evidence", ("identity_evidence_id",), "high"),
        TableSpec("participant_source_links", ("participant_source_link_id",), "high"),
        TableSpec("participant_equivalences", ("participant_equivalence_id",), "high"),
        TableSpec("participant_groups", ("participant_group_id",), "high"),
        TableSpec("participant_group_members", ("participant_key",), "high"),
        TableSpec("participant_issue_dispositions", ("issue_id",)),
    ),
    "correction": (
        TableSpec(
            "registry_meta", ("key",), "high",
            "key IN ('source_health','active_decision_set_sha256')",
        ),
        TableSpec("correction_observations", ("observation_id",)),
        TableSpec(
            "correction_cases", ("case_id",), "high",
            "current_revision_id IS NULL OR current_revision_id NOT IN "
            "(SELECT revision_id FROM correction_decisions WHERE source_kind='semantic_change_explanation')",
            nonsemantic_columns=("first_observed_at", "last_observed_at"),
        ),
        TableSpec("correction_proposals", ("proposal_id",)),
        TableSpec(
            "correction_decisions", ("revision_id",), "high",
            "source_kind!='semantic_change_explanation'",
        ),
        TableSpec(
            "correction_effects", ("effect_id",), "high",
            "revision_id NOT IN (SELECT revision_id FROM correction_decisions "
            "WHERE source_kind='semantic_change_explanation')",
        ),
        TableSpec(
            "correction_validations",
            ("validation_id",),
            "high",
            nonsemantic_columns=("executed_at", "observed_at_utc"),
        ),
        TableSpec("correction_releases", ("release_fingerprint",), "high"),
        TableSpec(
            "correction_release_revisions",
            ("release_fingerprint", "revision_id"),
            "high",
        ),
        TableSpec("correction_waivers", ("waiver_id",), "high"),
        TableSpec("agent_release_evidence_health", ("release_fingerprint",), "high"),
    ),
}

ARTIFACT_IDS = {
    "snapshot": "snapshot",
    "controlled": "controlled_access",
    "clinical": "clinical",
    "pathology": "pathology",
    "public": "public_non_dicom",
    "participant": "participant_inventory",
    "correction": "correction_registry",
}

GEOMETRY_SUMMARY_COLUMNS = {
    "geometry_status",
    "geometry_assessment_method",
    "geometry_assessment_source",
    "geometry_assessed_at_utc",
    "geometry_details_json",
}

PARTICIPANT_GEOMETRY_SUMMARY_COLUMNS = {
    "geometry_status",
    "geometry_checked_count",
    "geometry_regular_count",
    "geometry_not_regular_count",
    "geometry_not_checked_count",
}


def canonical_download_id(value: object) -> str:
    """Treat a scalar download ID and its singleton JSON-list form equally."""
    text = str(value or "")
    try:
        decoded = json.loads(text)
    except (TypeError, ValueError, json.JSONDecodeError):
        return text
    if isinstance(decoded, list) and len(decoded) == 1:
        return str(decoded[0] or "")
    return text


def accepted_geometry_refreshes(
    high_changes: list[dict[str, object]],
    assets: list[tuple[str, Path, Path | None]],
    report_path: Path | None,
) -> list[dict[str, object]]:
    """Recognize safe geometry invalidations and verified seed promotions."""
    if report_path is None:
        return []
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    records = payload.get("records")
    if not isinstance(records, list):
        raise RuntimeError("geometry refresh report records must be a list")
    changed_scopes = {
        (
            str(item.get("dataset_type") or ""),
            str(item.get("short_title") or ""),
            canonical_download_id(item.get("download_id")),
        )
        for item in records
        if isinstance(item, dict) and item.get("status") in {"new", "changed"}
    }
    unchanged_scopes = {
        (
            str(item.get("dataset_type") or ""),
            str(item.get("short_title") or ""),
            canonical_download_id(item.get("download_id")),
        )
        for item in records
        if isinstance(item, dict) and item.get("status") == "unchanged"
    }
    public_asset = next((item for item in assets if item[0] == "public"), None)
    relevant_scopes = changed_scopes | unchanged_scopes
    if not relevant_scopes or public_asset is None or public_asset[2] is None:
        return []
    _, new_path, old_path = public_asset
    if not old_path.exists():
        return []
    accepted: list[dict[str, object]] = []
    with sqlite3.connect(new_path) as new, sqlite3.connect(old_path) as old:
        install_comparison_views(new)
        install_comparison_views(old)
        columns = [
            str(row[1])
            for row in new.execute("PRAGMA table_info(public_non_dicom_assets)")
        ]
        selected = ", ".join(quote_identifier(name) for name in columns)
        new_rows: dict[str, dict[str, object]] = {}
        old_rows: dict[str, dict[str, object]] = {}
        for scope in relevant_scopes:
            parameters = tuple(scope[:2])
            for row in new.execute(
                f"SELECT {selected} FROM public_non_dicom_assets "
                "WHERE dataset_type=? AND short_title=?",
                parameters,
            ):
                record = dict(zip(columns, row))
                if canonical_download_id(record.get("download_id")) == scope[2]:
                    new_rows[str(record["asset_id"])] = record
            for row in old.execute(
                f"SELECT {selected} FROM public_non_dicom_assets "
                "WHERE dataset_type=? AND short_title=?",
                parameters,
            ):
                record = dict(zip(columns, row))
                if canonical_download_id(record.get("download_id")) == scope[2]:
                    old_rows[str(record["asset_id"])] = record
        for change in high_changes:
            if (
                change.get("artifact") != "public_non_dicom"
                or change.get("table") != "public_non_dicom_assets"
                or change.get("change_kind") != "modified"
            ):
                continue
            primary_key = change.get("primary_key")
            if not (
                isinstance(primary_key, list)
                and len(primary_key) == 1
                and isinstance(primary_key[0], list)
                and len(primary_key[0]) == 2
                and primary_key[0][0] == "asset_id"
            ):
                continue
            asset_id = str(primary_key[0][1])
            after = new_rows.get(asset_id)
            before = old_rows.get(asset_id)
            if after is None or before is None:
                continue
            changed_columns = {
                name for name in columns if canonical_value(before[name]) != canonical_value(after[name])
            }
            scope = tuple(
                canonical_download_id(after.get(name)) if name == "download_id"
                else str(after.get(name) or "")
                for name in ("dataset_type", "short_title", "download_id")
            )
            safe_after = (
                after.get("geometry_status") == "not_checked"
                and after.get("geometry_assessment_method") == "not_assessed"
                and (after.get("geometry_assessment_source") or "") == ""
                and after.get("geometry_assessed_at_utc") is None
                and after.get("geometry_details_json") == "{}"
            )
            safe_before = (
                before.get("geometry_status") == "not_checked"
                and before.get("geometry_assessment_method") == "not_assessed"
                and (before.get("geometry_assessment_source") or "") == ""
                and before.get("geometry_assessed_at_utc") is None
                and before.get("geometry_details_json") == "{}"
            )
            assessed_before = str(before.get("geometry_status") or "").startswith("checked_") or before.get("geometry_status") == "mixed"
            assessed_after = (
                (
                    str(after.get("geometry_status") or "").startswith("checked_")
                    or after.get("geometry_status") == "mixed"
                )
                and str(after.get("geometry_assessment_method") or "")
                not in {"", "not_assessed"}
                and bool(after.get("geometry_assessment_source"))
                and after.get("geometry_assessed_at_utc") is not None
            )
            if (
                scope in changed_scopes
                and changed_columns
                and changed_columns.issubset(GEOMETRY_SUMMARY_COLUMNS)
                and safe_after
                and assessed_before
            ):
                accepted.append({
                    **change,
                    "scope": list(scope),
                    "changed_columns": sorted(changed_columns),
                    "reason": "changed geometry scope safely invalidated pending HPC refresh",
                })
            elif (
                scope in unchanged_scopes
                and changed_columns
                and changed_columns.issubset(GEOMETRY_SUMMARY_COLUMNS)
                and safe_before
                and assessed_after
            ):
                accepted.append({
                    **change,
                    "scope": list(scope),
                    "changed_columns": sorted(changed_columns),
                    "reason": "unchanged geometry scope promoted from verified seed evidence",
                })
    participant_asset = next((item for item in assets if item[0] == "participant"), None)
    changed_datasets = {(scope[0], scope[1]) for scope in changed_scopes}
    unchanged_datasets = {(scope[0], scope[1]) for scope in unchanged_scopes}
    if participant_asset is not None and participant_asset[2] is not None:
        _, new_path, old_path = participant_asset
        if old_path.exists():
            with sqlite3.connect(new_path) as new, sqlite3.connect(old_path) as old:
                columns = [
                    str(row[1])
                    for row in new.execute("PRAGMA table_info(participant_assets)")
                ]
                selected = ", ".join(f"a.{quote_identifier(name)}" for name in columns)
                for change in high_changes:
                    if (
                        change.get("artifact") != "participant_inventory"
                        or change.get("table") != "participant_assets"
                        or change.get("change_kind") != "modified"
                    ):
                        continue
                    primary_key = change.get("primary_key")
                    if not (
                        isinstance(primary_key, list)
                        and len(primary_key) == 1
                        and isinstance(primary_key[0], list)
                        and len(primary_key[0]) == 2
                        and primary_key[0][0] == "participant_asset_id"
                    ):
                        continue
                    participant_asset_id = str(primary_key[0][1])
                    query = (
                        f"SELECT {selected}, p.dataset_type, p.short_title "
                        "FROM participant_assets a JOIN participants p USING(participant_key) "
                        "WHERE a.participant_asset_id=?"
                    )
                    after_row = new.execute(query, (participant_asset_id,)).fetchone()
                    before_row = old.execute(query, (participant_asset_id,)).fetchone()
                    if after_row is None or before_row is None:
                        continue
                    after = dict(zip((*columns, "dataset_type", "short_title"), after_row))
                    before = dict(zip((*columns, "dataset_type", "short_title"), before_row))
                    changed_columns = {
                        name for name in columns
                        if canonical_value(before[name]) != canonical_value(after[name])
                    }
                    safe_after = (
                        after.get("geometry_status") == "not_checked"
                        and int(after.get("geometry_checked_count") or 0) == 0
                        and int(after.get("geometry_regular_count") or 0) == 0
                        and int(after.get("geometry_not_regular_count") or 0) == 0
                        and int(after.get("geometry_not_checked_count") or 0) > 0
                    )
                    safe_before = (
                        before.get("geometry_status") == "not_checked"
                        and int(before.get("geometry_checked_count") or 0) == 0
                        and int(before.get("geometry_regular_count") or 0) == 0
                        and int(before.get("geometry_not_regular_count") or 0) == 0
                        and int(before.get("geometry_not_checked_count") or 0) > 0
                    )
                    assessed_before = int(before.get("geometry_checked_count") or 0) > 0
                    assessed_after = (
                        after.get("geometry_status") != "not_checked"
                        and int(after.get("geometry_checked_count") or 0) > 0
                    )
                    dataset = (
                        str(after.get("dataset_type") or ""),
                        str(after.get("short_title") or ""),
                    )
                    if (
                        dataset in changed_datasets
                        and changed_columns
                        and changed_columns.issubset(PARTICIPANT_GEOMETRY_SUMMARY_COLUMNS)
                        and safe_after
                        and assessed_before
                    ):
                        accepted.append({
                            **change,
                            "scope": [*dataset, "*"],
                            "changed_columns": sorted(changed_columns),
                            "reason": "participant geometry summary safely invalidated by changed public scope",
                        })
                    elif (
                        dataset in unchanged_datasets
                        and changed_columns
                        and changed_columns.issubset(PARTICIPANT_GEOMETRY_SUMMARY_COLUMNS)
                        and safe_before
                        and assessed_after
                    ):
                        accepted.append({
                            **change,
                            "scope": [*dataset, "*"],
                            "changed_columns": sorted(changed_columns),
                            "reason": "participant geometry summary promoted by verified public seed evidence",
                        })
    return accepted


def accepted_predecessor_link_changes(
    high_changes: list[dict[str, object]],
    assets: list[tuple[str, Path, Path | None]],
    baseline_fingerprint: str,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Accept one exact, healthy, append-only link to the compared release."""
    if not re.fullmatch(r"[0-9a-f]{64}", baseline_fingerprint):
        return [], []
    correction = next((item for item in assets if item[0] == "correction"), None)
    if correction is None or correction[2] is None or not correction[2].exists():
        return [], []
    _, new_path, old_path = correction
    relevant_tables = {
        "correction_releases",
        "correction_release_revisions",
        "agent_release_evidence_health",
    }
    candidates = [
        change for change in high_changes
        if change.get("artifact") == "correction_registry"
        and change.get("table") in relevant_tables
        and dict(change.get("primary_key") or []).get("release_fingerprint")
        == baseline_fingerprint
    ]
    release_changes = [
        change for change in candidates
        if change.get("table") == "correction_releases"
    ]
    health_changes = [
        change for change in candidates
        if change.get("table") == "agent_release_evidence_health"
    ]
    revision_changes = [
        change for change in candidates
        if change.get("table") == "correction_release_revisions"
    ]
    if (
        len(release_changes) != 1
        or len(health_changes) != 1
        or not revision_changes
        or any(change.get("change_kind") != "added" for change in candidates)
    ):
        return [], []
    try:
        with sqlite3.connect(new_path) as new, sqlite3.connect(old_path) as old:
            if old.execute(
                "SELECT 1 FROM correction_releases WHERE release_fingerprint=?",
                (baseline_fingerprint,),
            ).fetchone():
                return [], []
            release = new.execute(
                """SELECT release_tag,first_seen_at,last_seen_at,
                          decision_set_sha256,source_health,change_report_sha256
                   FROM correction_releases WHERE release_fingerprint=?""",
                (baseline_fingerprint,),
            ).fetchall()
            if len(release) != 1:
                return [], []
            (
                release_tag, first_seen_at, last_seen_at, decision_set_sha256,
                source_health, change_report_sha256,
            ) = map(str, release[0])
            if (
                source_health != "verified_current"
                or first_seen_at != last_seen_at
                or not release_tag.endswith(f"-{baseline_fingerprint[:12]}")
                # link-release permits an absent report hash, and the source
                # workflow links verified immutable predecessors without one.
                # A supplied hash must still be well formed; release identity
                # remains bound to the baseline and exact prior decision set.
                or (change_report_sha256 != "" and not re.fullmatch(
                    r"[0-9a-f]{64}", change_report_sha256
                ))
            ):
                return [], []
            old_active = [
                str(row[0]) for row in old.execute(
                    """SELECT revision_id FROM agent_active_corrections
                       WHERE source_kind!='semantic_change_explanation'
                       ORDER BY revision_id"""
                )
            ]
            new_members = [
                str(row[0]) for row in new.execute(
                    """SELECT revision_id FROM correction_release_revisions
                       WHERE release_fingerprint=? ORDER BY revision_id""",
                    (baseline_fingerprint,),
                )
            ]
            expected_digest = hashlib.sha256(
                json.dumps(
                    old_active, ensure_ascii=False, sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            if new_members != old_active or decision_set_sha256 != expected_digest:
                return [], []
            candidate_revision_ids = sorted(
                dict(change["primary_key"])["revision_id"]
                for change in revision_changes
            )
            if candidate_revision_ids != new_members:
                return [], []
            health = new.execute(
                """SELECT source_health,decision_set_sha256,
                          active_revision_count,stale_revision_count
                   FROM agent_release_evidence_health
                   WHERE release_fingerprint=?""",
                (baseline_fingerprint,),
            ).fetchall()
            if len(health) != 1 or tuple(health[0]) != (
                "verified_current", decision_set_sha256, len(new_members), 0,
            ):
                return [], []
    except (KeyError, TypeError, ValueError, sqlite3.Error):
        return [], []
    expected_count = 2 + len(revision_changes)
    if len(candidates) != expected_count:
        return [], []
    return candidates, [{
        "release_fingerprint": baseline_fingerprint,
        "release_tag": release_tag,
        "source_health": source_health,
        "active_revision_count": len(revision_changes),
        "accepted_change_count": expected_count,
        "decision_set_sha256": decision_set_sha256,
        "change_report_sha256": change_report_sha256,
    }]


def quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def object_columns(conn: sqlite3.Connection, name: str) -> set[str]:
    try:
        return {
            str(row[1])
            for row in conn.execute(
                f"PRAGMA table_info({quote_identifier(name)})"
            )
        }
    except sqlite3.Error:
        return set()


def validate_declared_key(conn: sqlite3.Connection, spec: TableSpec) -> None:
    if not spec.keys:
        raise RuntimeError(f"high-severity object has no declared key: {spec.name}")
    row = conn.execute(
        "SELECT type FROM sqlite_master WHERE name=?", (spec.name,)
    ).fetchone()
    if row is None:
        return
    info = list(conn.execute(f"PRAGMA main.table_info({quote_identifier(spec.name)})"))
    columns = {str(item[1]) for item in info}
    if not set(spec.keys).issubset(columns):
        raise RuntimeError(f"declared key columns are absent from {spec.name}")
    physical = tuple(
        str(item[1]) for item in sorted(info, key=lambda item: int(item[5]) or 10**9)
        if int(item[5]) > 0
    )
    if str(row[0]) == "table" and physical != spec.keys:
        raise RuntimeError(
            f"configured key for {spec.name} differs from SQLite primary key: "
            f"configured={spec.keys!r}, sqlite={physical!r}"
        )
    selected = ",".join(quote_identifier(key) for key in spec.keys)
    where = f" WHERE {spec.where}" if spec.where else ""
    duplicate = conn.execute(
        f"SELECT 1 FROM {quote_identifier(spec.name)}{where} "
        f"GROUP BY {selected} HAVING COUNT(*)>1 LIMIT 1"
    ).fetchone()
    if duplicate:
        raise RuntimeError(f"declared key is not unique for {spec.name}")


def row_count(conn: sqlite3.Connection, spec: TableSpec) -> int | None:
    if not object_columns(conn, spec.name):
        return None
    where = f" WHERE {spec.where}" if spec.where else ""
    return int(
        conn.execute(
            f"SELECT COUNT(*) FROM {quote_identifier(spec.name)}{where}"
        ).fetchone()[0]
    )


def key_rows(
    conn: sqlite3.Connection,
    spec: TableSpec,
    *,
    limit: int | None = None,
) -> list[tuple[str, ...]]:
    columns = object_columns(conn, spec.name)
    if not spec.keys or not set(spec.keys).issubset(columns):
        return []
    selected = ", ".join(quote_identifier(key) for key in spec.keys)
    sql = (
        f"SELECT DISTINCT {selected} FROM {quote_identifier(spec.name)}"
    )
    if spec.where:
        sql += f" WHERE {spec.where}"
    sql += f" ORDER BY {selected}"
    if limit is not None:
        sql += f" LIMIT {int(limit)}"
    return [
        tuple("" if value is None else str(value) for value in row)
        for row in conn.execute(sql)
    ]


def format_key(row: Iterable[str]) -> str:
    return " / ".join(value or "(blank)" for value in row)


def canonical_value(value: object) -> object:
    if isinstance(value, bytes):
        return {"bytes_sha256": hashlib.sha256(value).hexdigest(), "bytes": len(value)}
    return value


def without_opaque_provenance_ids(value: object) -> object:
    """Remove derived row/fact identifiers while preserving provenance content."""
    if isinstance(value, dict):
        return {
            key: without_opaque_provenance_ids(item)
            for key, item in value.items()
            if key != "source_row_id" and not key.endswith("fact_id")
        }
    if isinstance(value, list):
        return [without_opaque_provenance_ids(item) for item in value]
    return value


def comparison_value(spec: TableSpec, column: str, value: object) -> object:
    canonical = canonical_value(value)
    if (
        isinstance(canonical, str)
        and (
            column in {"raw_json", "normalized_json"}
            or column.endswith("_json")
        )
    ):
        try:
            canonical = json.loads(canonical)
        except json.JSONDecodeError:
            pass
    if spec.name == "agent_datacite_dois" and column == "normalized_json":
        parsed = canonical
        if isinstance(parsed, dict):
            for key in ("citation_count", "view_count", "download_count", "reference_count"):
                parsed.pop(key, None)
        return parsed
    if spec.name != "clinical_facts" or column != "provenance_json":
        return canonical
    return without_opaque_provenance_ids(canonical)


def keyed_row_digests(
    conn: sqlite3.Connection, spec: TableSpec
) -> Iterable[tuple[tuple[str, ...], str]]:
    """Stream stable keys and complete row digests in key order."""
    columns = [
        str(row[1])
        for row in conn.execute(f"PRAGMA table_info({quote_identifier(spec.name)})")
        if str(row[1]) not in spec.nonsemantic_columns
    ]
    if not spec.keys or not set(spec.keys).issubset(columns):
        return
    selected = ", ".join(quote_identifier(name) for name in columns)
    ordering = ", ".join(quote_identifier(name) for name in spec.keys)
    sql = f"SELECT {selected} FROM {quote_identifier(spec.name)}"
    if spec.where:
        sql += f" WHERE {spec.where}"
    sql += f" ORDER BY {ordering}"
    for row in conn.execute(sql):
        values = dict(zip(columns, row))
        key = tuple("" if values[name] is None else str(values[name]) for name in spec.keys)
        payload = json.dumps(
            {name: canonical_value(values[name]) for name in columns},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
        yield key, hashlib.sha256(payload).hexdigest()


def keyed_row_records(
    conn: sqlite3.Connection, spec: TableSpec
) -> Iterable[tuple[tuple[str, ...], str, str, str, str]]:
    """Stream key, full-row digest, and key-independent content digest."""
    columns = [
        str(row[1])
        for row in conn.execute(f"PRAGMA table_info({quote_identifier(spec.name)})")
        if str(row[1]) not in spec.nonsemantic_columns
    ]
    if not spec.keys or not set(spec.keys).issubset(columns):
        return
    selected = ", ".join(quote_identifier(name) for name in columns)
    ordering = ", ".join(quote_identifier(name) for name in spec.keys)
    sql = f"SELECT {selected} FROM {quote_identifier(spec.name)}"
    if spec.where:
        sql += f" WHERE {spec.where}"
    sql += f" ORDER BY {ordering}"
    for row in conn.execute(sql):
        values = dict(zip(columns, row))
        key = tuple("" if values[name] is None else str(values[name]) for name in spec.keys)
        full_payload = {
            name: comparison_value(spec, name, values[name]) for name in columns
        }
        content_payload = {
            name: value for name, value in full_payload.items()
            if name not in spec.keys
            and name not in spec.migration_nonsemantic_columns
        }
        source_kind = str(values.get("source_kind") or "")
        provenance = full_payload.get("provenance_json")
        positionless_sha256 = ""
        if (
            spec.name == "clinical_facts" and source_kind == "idc_clinical"
            and isinstance(provenance, dict) and type(provenance.get("row_number")) is int
        ):
            positionless_payload = {
                **full_payload,
                "provenance_json": {k: v for k, v in provenance.items() if k != "row_number"},
            }
            positionless_sha256 = hashlib.sha256(json.dumps(
                positionless_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")).hexdigest()
        yield (
            key,
            hashlib.sha256(json.dumps(
                full_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")).hexdigest(),
            hashlib.sha256(json.dumps(
                content_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")).hexdigest(),
            source_kind,
            positionless_sha256,
        )


def compare_keyed_rows(
    new: sqlite3.Connection, old: sqlite3.Connection, spec: TableSpec,
    *, max_items: int,
) -> tuple[
    int, int, int, list[tuple[str, tuple[str, ...]]],
    list[tuple[str, tuple[str, ...], str, str]], list[dict[str, object]],
]:
    new_rows = iter(keyed_row_records(new, spec))
    old_rows = iter(keyed_row_records(old, spec))
    new_item = next(new_rows, None)
    old_item = next(old_rows, None)
    added = removed = modified = 0
    examples: list[tuple[str, tuple[str, ...]]] = []
    changes: list[tuple[str, tuple[str, ...], str, str]] = []
    added_by_content: dict[str, list[tuple[tuple[str, ...], str, str]]] = {}
    removed_by_content: dict[str, list[tuple[tuple[str, ...], str, str]]] = {}
    while new_item is not None or old_item is not None:
        if old_item is None or (new_item is not None and new_item[0] < old_item[0]):
            added += 1
            if len(examples) < max_items:
                examples.append(("added", new_item[0]))
            changes.append(("added", new_item[0], "", new_item[1]))
            added_by_content.setdefault(new_item[2], []).append(
                (new_item[0], new_item[1], new_item[3])
            )
            new_item = next(new_rows, None)
        elif new_item is None or old_item[0] < new_item[0]:
            removed += 1
            if len(examples) < max_items:
                examples.append(("removed", old_item[0]))
            changes.append(("removed", old_item[0], old_item[1], ""))
            removed_by_content.setdefault(old_item[2], []).append(
                (old_item[0], old_item[1], old_item[3])
            )
            old_item = next(old_rows, None)
        else:
            # The original row number remains in the audit record and exact
            # report hashes. Moving an otherwise identical IDC fact is benign.
            same_idc_fact = bool(new_item[4]) and new_item[4] == old_item[4]
            if new_item[1] != old_item[1] and not same_idc_fact:
                modified += 1
                if len(examples) < max_items:
                    examples.append(("modified", new_item[0]))
                changes.append(("modified", new_item[0], old_item[1], new_item[1]))
            new_item = next(new_rows, None)
            old_item = next(old_rows, None)
    migrations: list[dict[str, object]] = []
    nongating_added: set[tuple[str, ...]] = set()
    nongating_removed: set[tuple[str, ...]] = set()
    for content_sha in sorted(set(added_by_content).intersection(removed_by_content)):
        added_rows = added_by_content[content_sha]
        removed_rows = removed_by_content[content_sha]
        rows = added_rows + removed_rows
        scopes = {scope for _, _, scope in rows}
        multiset_identity_scopes = {
            "cda",
            "tcia_collection_subject_inheritance",
            "wordpress_dataset_inference",
            "tcia_clinical_download",
        }
        # Equal payloads from explicitly recognized identity-only source
        # classes form multisets. Pair them deterministically even when
        # repeated; any count imbalance remains a real add/remove. Mixed or
        # unrecognized sources retain the stricter one-to-one rule.
        if len(scopes) == 1 and scopes.issubset(multiset_identity_scopes):
            pairs = zip(sorted(removed_rows), sorted(added_rows))
        elif len(added_rows) == len(removed_rows) == 1:
            pairs = zip(removed_rows, added_rows)
        else:
            continue
        for removed_row, added_row in pairs:
            old_key, old_digest, old_scope = removed_row
            new_key, new_digest, new_scope = added_row
            is_cda_identity_migration = old_scope == new_scope == "cda"
            is_inherited_identity_migration = (
                old_scope == new_scope == "tcia_collection_subject_inheritance"
            )
            is_wordpress_identity_migration = (
                old_scope == new_scope == "wordpress_dataset_inference"
            )
            is_official_clinical_identity_migration = (
                old_scope == new_scope == "tcia_clinical_download"
            )
            is_nonsemantic_identity_migration = (
                is_cda_identity_migration
                or is_inherited_identity_migration
                or is_wordpress_identity_migration
                or is_official_clinical_identity_migration
            )
            if is_nonsemantic_identity_migration:
                nongating_added.add(new_key)
                nongating_removed.add(old_key)
            migrations.append({
                "old_primary_key": [
                    [column, value] for column, value in zip(spec.keys, old_key)
                ],
                "new_primary_key": [
                    [column, value] for column, value in zip(spec.keys, new_key)
                ],
                "old_row_sha256": old_digest,
                "new_row_sha256": new_digest,
                "non_primary_key_content_sha256": content_sha,
                "gate_status": (
                    "nonsemantic_cda_identity_migration"
                    if is_cda_identity_migration
                    else (
                        "nonsemantic_inherited_identity_migration"
                        if is_inherited_identity_migration
                        else (
                            "nonsemantic_wordpress_identity_migration"
                            if is_wordpress_identity_migration
                            else (
                                "nonsemantic_official_clinical_identity_migration"
                                if is_official_clinical_identity_migration
                                else "review_required"
                            )
                        )
                    )
                ),
            })
    if nongating_added or nongating_removed:
        added -= len(nongating_added)
        removed -= len(nongating_removed)
        changes = [
            change for change in changes
            if not (
                (change[0] == "added" and change[1] in nongating_added)
                or (change[0] == "removed" and change[1] in nongating_removed)
            )
        ]
        examples = [
            example for example in examples
            if not (
                (example[0] == "added" and example[1] in nongating_added)
                or (example[0] == "removed" and example[1] in nongating_removed)
            )
        ]
    return added, removed, modified, examples, changes, migrations


def load_explanations(
    path: Path | None, *, allowed_artifacts: set[str],
) -> tuple[list[dict[str, object]], list[dict[str, object]], list[str]]:
    """Load only approved effects on current approved decision revisions."""
    if path is None:
        return [], [], []
    explanations: list[dict[str, object]] = []
    aggregate_explanations: list[dict[str, object]] = []
    malformed: list[str] = []
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as conn:
        rows = conn.execute(
            """SELECT e.effect_id,e.artifact,e.entity_table,e.entity_id,
                      e.effect_kind,e.before_sha256,e.after_sha256
                 FROM correction_effects e
                 JOIN correction_decisions d USING(revision_id)
                 JOIN correction_cases c
                   ON c.case_id=d.case_id AND c.current_revision_id=d.revision_id
                WHERE e.effect_status='approved'
                  AND d.status='approved' AND d.stale_status='current'
                ORDER BY e.effect_id"""
        )
        for effect_id, artifact, table, entity_id, kind, before, after in rows:
            if str(artifact) not in allowed_artifacts:
                continue
            try:
                primary_key = json.loads(str(entity_id))
                if (
                    not isinstance(primary_key, list)
                    or not primary_key
                    or any(
                        not isinstance(item, list)
                        or len(item) != 2
                        or not isinstance(item[0], str)
                        or not isinstance(item[1], str)
                        for item in primary_key
                    )
                ):
                    raise ValueError("primary key must be a non-empty ordered [name,value] list")
                if kind not in {"added", "removed", "modified"}:
                    raise ValueError("change kind is invalid")
                before = str(before or "")
                after = str(after or "")
                for label, value in (("before", before), ("after", after)):
                    if value and (len(value) != 64 or any(c not in "0123456789abcdef" for c in value.lower())):
                        raise ValueError(f"{label} SHA-256 is invalid")
                if kind == "added" and (before or not after):
                    raise ValueError("added effects require only an after SHA-256")
                if kind == "removed" and (not before or after):
                    raise ValueError("removed effects require only a before SHA-256")
                if kind == "modified" and (not before or not after or before == after):
                    raise ValueError("modified effects require distinct before/after SHA-256 values")
                if (
                    len(primary_key) in {2, 4}
                    and primary_key[0][0] == "semantic_change_batch_sha256"
                    and primary_key[1][0] == "change_count"
                ):
                    change_count = int(primary_key[1][1])
                    if (
                        kind != "added" or before or after != primary_key[0][1]
                        or change_count < 1
                    ):
                        raise ValueError("aggregate semantic batch effect is invalid")
                    batch = {
                        "effect_id": str(effect_id), "artifact": str(artifact),
                        "table": str(table), "change_count": change_count,
                        "changes_sha256": str(after),
                    }
                    if len(primary_key) == 4:
                        if [part[0] for part in primary_key[2:]] != [
                            "change_kinds", "excluded_primary_keys"
                        ]:
                            raise ValueError("aggregate semantic batch scope is invalid")
                        kinds = json.loads(primary_key[2][1])
                        excluded = json.loads(primary_key[3][1])
                        if not isinstance(kinds, list) or not kinds or any(
                            item not in ("added", "removed", "modified") for item in kinds
                        ) or not isinstance(excluded, list) or any(
                            not isinstance(key, list) or not key or any(
                                not isinstance(pair, list) or len(pair) != 2
                                or not all(isinstance(part, str) for part in pair)
                                for pair in key
                            ) for key in excluded
                        ):
                            raise ValueError("aggregate semantic batch scope is invalid")
                        batch["change_kinds"] = kinds
                        batch["excluded_primary_keys"] = {
                            tuple(tuple(pair) for pair in key) for key in excluded
                        }
                    aggregate_explanations.append(batch)
                    continue
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                malformed.append(f"{effect_id}: {exc}")
                continue
            explanations.append({
                "effect_id": str(effect_id), "artifact": str(artifact),
                "table": str(table), "primary_key": primary_key,
                "change_kind": str(kind), "before_sha256": before,
                "after_sha256": after,
            })
    return explanations, aggregate_explanations, malformed


def explanation_identity(change: dict[str, object]) -> str:
    return json.dumps(
        {key: change[key] for key in (
            "artifact", "table", "primary_key", "change_kind",
            "before_sha256", "after_sha256",
        )}, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    )


def aggregate_explanation_identity(changes: list[dict[str, object]]) -> str:
    normalized = [
        {key: change[key] for key in (
            "artifact", "table", "primary_key", "change_kind",
            "before_sha256", "after_sha256",
        )}
        for change in changes
    ]
    normalized.sort(key=explanation_identity)
    return hashlib.sha256(
        json.dumps(
            normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()


def match_semantic_explanations(
    high_changes: list[dict[str, object]],
    explanations: list[dict[str, object]],
    aggregate_explanations: list[dict[str, object]],
    *,
    accepted_identities: set[str] | None = None,
) -> tuple[list[str], list[str], list[dict[str, object]], list[str]]:
    by_identity: dict[str, list[dict[str, object]]] = {}
    for explanation in explanations:
        by_identity.setdefault(explanation_identity(explanation), []).append(explanation)
    accepted = accepted_identities or set()
    consumed: list[str] = []
    duplicates: list[str] = []
    unmatched: list[dict[str, object]] = []
    for change in high_changes:
        identity = explanation_identity(change)
        if identity in accepted:
            continue
        matches = by_identity.get(identity, [])
        if len(matches) == 1:
            consumed.append(str(matches[0]["effect_id"]))
        elif len(matches) > 1:
            duplicates.append(identity)
        else:
            unmatched.append(change)
    aggregates_by_table: dict[tuple[str, str], list[dict[str, object]]] = {}
    for explanation in aggregate_explanations:
        table_key = (str(explanation["artifact"]), str(explanation["table"]))
        aggregates_by_table.setdefault(table_key, []).append(explanation)
    unexplained: list[dict[str, object]] = []
    grouped: dict[tuple[str, str], list[dict[str, object]]] = {}
    for change in unmatched:
        grouped.setdefault((str(change["artifact"]), str(change["table"])), []).append(change)
    for table_key, changes in grouped.items():
        matches: list[tuple[str, set[int]]] = []
        for batch in aggregates_by_table.get(table_key, []):
            if "change_kinds" in batch:
                selected = {
                    index for index, change in enumerate(changes)
                    if change["change_kind"] in batch["change_kinds"]
                    and tuple(tuple(pair) for pair in change["primary_key"])
                    not in batch["excluded_primary_keys"]
                }
            elif len(changes) == batch["change_count"]:
                selected = set(range(len(changes)))
            else:
                continue
            if len(selected) == batch["change_count"] and aggregate_explanation_identity(
                [changes[index] for index in sorted(selected)]
            ) == batch["changes_sha256"]:
                matches.append((str(batch["effect_id"]), selected))
        covered: set[int] = set()
        overlap: set[int] = set()
        for _, selected in matches:
            overlap.update(covered & selected)
            covered.update(selected)
        approved: set[int] = set()
        for effect_id, selected in matches:
            if selected & overlap:
                duplicates.append(effect_id)
            else:
                consumed.append(effect_id)
                approved.update(selected)
        unexplained.extend(change for index, change in enumerate(changes) if index not in approved)
    all_effects = explanations + aggregate_explanations
    consumed_set = set(consumed)
    unused = sorted(
        str(item["effect_id"]) for item in all_effects
        if str(item["effect_id"]) not in consumed_set
    )
    return sorted(consumed), sorted(duplicates), unexplained, unused


def screening_reviews(conn: sqlite3.Connection) -> dict[str, dict[str, str]]:
    columns = object_columns(conn, "clinical_dataset_inferences")
    required = {
        "short_title",
        "concept",
        "review_required",
        "review_reason",
        "screening_signal",
        "raw_value",
        "candidate_subjects",
        "subjects_applied",
        "subjects_suppressed",
    }
    if not required.issubset(columns):
        return {}
    rows = conn.execute(
        """SELECT short_title, review_reason, screening_signal, raw_value,
                  candidate_subjects, subjects_applied, subjects_suppressed
           FROM clinical_dataset_inferences
           WHERE concept = 'primary_diagnosis' AND review_required = 1
           ORDER BY short_title"""
    )
    return {
        str(row[0]): {
            "reason": str(row[1] or ""),
            "signal": str(row[2] or ""),
            "label": str(row[3] or ""),
            "candidate_subjects": str(row[4] or 0),
            "subjects_applied": str(row[5] or 0),
            "subjects_suppressed": str(row[6] or 0),
        }
        for row in rows
    }


def screening_resolutions(
    conn: sqlite3.Connection,
) -> dict[str, dict[str, str]]:
    columns = object_columns(conn, "clinical_dataset_inferences")
    required = {
        "short_title",
        "concept",
        "review_required",
        "review_reason",
        "review_evidence",
        "raw_value",
        "subjects_applied",
    }
    if not required.issubset(columns):
        return {}
    rows = conn.execute(
        """SELECT short_title, review_reason, review_evidence, raw_value,
                  subjects_applied
           FROM clinical_dataset_inferences
           WHERE concept = 'primary_diagnosis'
             AND review_required = 0
             AND review_reason LIKE 'screening_review_resolved_%'
           ORDER BY short_title"""
    )
    return {
        str(row[0]): {
            "reason": str(row[1] or ""),
            "evidence": str(row[2] or ""),
            "label": str(row[3] or ""),
            "subjects_applied": str(row[4] or 0),
        }
        for row in rows
    }


def github_escape(value: str) -> str:
    return (
        value.replace("%", "%25")
        .replace("\r", "%0D")
        .replace("\n", "%0A")
    )


def correction_baseline_mode(path: Path) -> dict[str, object]:
    """Load the exact bootstrap disposition from a validated registry."""
    with sqlite3.connect(path) as conn:
        meta = dict(conn.execute("SELECT key,value FROM registry_meta"))
        evidence_json = meta.get("bootstrap_evidence_json", "")
        evidence_sha = meta.get("bootstrap_evidence_sha256", "")
        if not evidence_json or hashlib.sha256(evidence_json.encode("utf-8")).hexdigest() != evidence_sha:
            raise RuntimeError("correction baseline lacks hash-valid bootstrap evidence")
        evidence = json.loads(evidence_json)
        baseline = evidence.get("baseline_mode")
        prior = evidence.get("prior_published_bundle") or {}
        initial = evidence.get("initial_registry") or {}
        scope = evidence.get("authorization_scope")
        if baseline != {
            "reason": "component_absent_in_verified_prior_contract",
            "gating_disposition": "baseline_established_not_compared",
        }:
            raise RuntimeError("correction baseline disposition is not exact")
        if scope != {
            "allows_initial_registry_baseline": True,
            "allows_metadata_row_changes": False,
            "allows_future_missing_or_corrupt_registry": False,
        }:
            raise RuntimeError("correction baseline authorization scope is not exact")
        if (
            prior.get("schema_version") != 2
            or prior.get("correction_component_absent") is not True
            or prior.get("release_fingerprint")
               != meta.get("bootstrap_prior_release_fingerprint")
            or initial.get("decision_set_sha256")
               != meta.get("active_decision_set_sha256")
            or initial.get("source_health") != "verified_current"
        ):
            raise RuntimeError("correction baseline evidence is inconsistent")
        validation = conn.execute(
            """SELECT status,evidence_sha256 FROM correction_validations
               WHERE rule_id='initial_registry_bootstrap'"""
        ).fetchall()
        if len(validation) != 1 or tuple(validation[0]) != ("passed", evidence_sha):
            raise RuntimeError("correction baseline validation is missing or inconsistent")
        prior_state_counts = {
            "correction_releases": conn.execute(
                "SELECT COUNT(*) FROM correction_releases"
            ).fetchone()[0],
            "correction_release_revisions": conn.execute(
                "SELECT COUNT(*) FROM correction_release_revisions"
            ).fetchone()[0],
            "consumed_effects": conn.execute(
                """SELECT COUNT(*) FROM correction_effects
                   WHERE effect_status='consumed' OR build_fingerprint!=''"""
            ).fetchone()[0],
        }
        if any(prior_state_counts.values()):
            raise RuntimeError(
                "correction baseline cannot authorize a missing prior registry after "
                "release linkage or semantic-effect consumption: "
                + json.dumps(prior_state_counts, sort_keys=True)
            )
        return {
            "component": "correction_registry",
            "prior_release_fingerprint": prior["release_fingerprint"],
            "prior_manifest_sha256": prior["manifest_sha256"],
            "evidence_sha256": evidence_sha,
            **baseline,
        }


def compare_asset(
    name: str,
    new_path: Path,
    old_path: Path | None,
    *,
    max_items: int,
) -> tuple[
    list[dict[str, object]], list[str], list[str],
    list[dict[str, object]], list[dict[str, object]],
]:
    new = sqlite3.connect(new_path)
    old = sqlite3.connect(old_path) if old_path and old_path.exists() else None
    if name == "public":
        install_comparison_views(new)
        if old is not None:
            install_comparison_views(old)
    rows: list[dict[str, object]] = []
    details: list[str] = []
    warnings: list[str] = []
    high_changes: list[dict[str, object]] = []
    primary_key_migrations: list[dict[str, object]] = []
    for spec in PROFILES[name]:
        new_count = row_count(new, spec)
        if new_count is None:
            continue
        old_count = row_count(old, spec) if old else None
        if spec.severity == "high":
            validate_declared_key(new, spec)
            if old_count is not None and old is not None:
                validate_declared_key(old, spec)
        old_display = 0 if old_count is None else old_count
        added = max(new_count - old_display, 0)
        removed = max(old_display - new_count, 0)
        modified = 0
        changed_keys: list[tuple[str, tuple[str, ...]]] = []
        semantic_changes: list[tuple[str, tuple[str, ...], str, str]] = []
        if spec.keys:
            if old is None or old_count is None:
                changed_keys = [("added", item) for item in key_rows(new, spec, limit=max_items)]
                added = new_count
                if old is not None and spec.name == 'participant_equivalences':
                    semantic_changes = [('added', row[0], '', row[1]) for row in keyed_row_records(new, spec)]
            else:
                (
                    added, removed, modified, changed_keys, semantic_changes,
                    table_migrations,
                ) = compare_keyed_rows(new, old, spec, max_items=max_items)
                for migration in table_migrations:
                    primary_key_migrations.append({
                        "artifact": ARTIFACT_IDS[name],
                        "table": spec.name,
                        **migration,
                    })
        rows.append(
            {
                "asset": name,
                "table": spec.name,
                "old": old_count,
                "new": new_count,
                "added": added,
                "removed": removed,
                "modified": modified,
                "severity": spec.severity,
            }
        )
        if changed_keys:
            details.append(
                f"**{name} · {spec.name}**\n\n"
                + "\n".join(
                    f"- {kind}: `{format_key(row)}`" for kind, row in changed_keys
                )
            )
        if added or removed or modified:
            if added and not removed and not modified:
                warnings.append(
                    f"{name}: {spec.name} added {added:,} row"
                    f"{'s' if added != 1 else ''}"
                )
            else:
                warnings.append(
                    f"{name}: {spec.name} added {added:,}, removed {removed:,}, "
                    f"modified {modified:,} rows"
                )
            if spec.severity == "high" and old is not None:
                for kind, key, before, after in semantic_changes:
                    high_changes.append({
                        "artifact": ARTIFACT_IDS[name],
                        "table": spec.name,
                        "primary_key": [[column, value] for column, value in zip(spec.keys, key)],
                        "change_kind": kind,
                        "before_sha256": before,
                        "after_sha256": after,
                    })
    if old is None:
        warnings.append(
            f"{name}: no previous SQLite was available; report uses a new baseline"
        )
    new.close()
    if old:
        old.close()
    return rows, details, warnings, high_changes, primary_key_migrations


def build_report(args: argparse.Namespace) -> tuple[str, list[str], dict[str, object]]:
    assets: list[tuple[str, Path, Path | None]] = []
    for name in PROFILES:
        new_value = getattr(args, f"{name}_new")
        old_value = getattr(args, f"{name}_old")
        if new_value:
            assets.append(
                (
                    name,
                    Path(new_value),
                    Path(old_value) if old_value else None,
                )
            )
    if not assets:
        raise RuntimeError("Pass at least one --<asset>-new SQLite path")
    baseline_fingerprint = str(getattr(args, "baseline_fingerprint", "") or "")

    comparison_rows: list[dict[str, object]] = []
    detail_blocks: list[str] = []
    warnings: list[str] = []
    high_changes: list[dict[str, object]] = []
    primary_key_migrations: list[dict[str, object]] = []
    baseline_modes: list[dict[str, object]] = []
    for name, new_path, old_path in assets:
        rows, details, asset_warnings, asset_high, asset_migrations = compare_asset(
            name, new_path, old_path, max_items=args.max_items
        )
        comparison_rows.extend(rows)
        detail_blocks.extend(details)
        warnings.extend(asset_warnings)
        high_changes.extend(asset_high)
        primary_key_migrations.extend(asset_migrations)
        if name == "correction" and old_path is None:
            try:
                baseline_modes.append(correction_baseline_mode(new_path))
            except (KeyError, TypeError, ValueError, json.JSONDecodeError, sqlite3.Error) as exc:
                raise RuntimeError(f"invalid correction baseline: {exc}") from exc

    explanations, aggregate_explanations, malformed_explanations = load_explanations(
        Path(args.explanations_db) if getattr(args, "explanations_db", None) else None,
        allowed_artifacts={ARTIFACT_IDS[name] for name, _, _ in assets},
    )
    geometry_refreshes = accepted_geometry_refreshes(
        high_changes,
        assets,
        Path(args.geometry_refresh_report)
        if getattr(args, "geometry_refresh_report", None)
        else None,
    )
    accepted_geometry_identities = {
        explanation_identity(item) for item in geometry_refreshes
    }
    predecessor_changes, predecessor_links = accepted_predecessor_link_changes(
        high_changes, assets, baseline_fingerprint
    )
    accepted_predecessor_identities = {
        explanation_identity(item) for item in predecessor_changes
    }
    consumed, duplicates, unexplained_changes, unused = match_semantic_explanations(
        high_changes, explanations, aggregate_explanations,
        accepted_identities=(
            accepted_geometry_identities | accepted_predecessor_identities
        ),
    )
    unexplained_high = [
        f"{item['artifact']}.{item['table']}: {item['change_kind']} "
        + "/".join(str(value) for _, value in item["primary_key"])
        for item in unexplained_changes
    ]

    review_rows: list[tuple[str, dict[str, str], bool]] = []
    resolution_rows: list[tuple[str, dict[str, str], bool]] = []
    clinical_asset = next(
        (asset for asset in assets if asset[0] == "clinical"), None
    )
    if clinical_asset:
        _, new_path, old_path = clinical_asset
        new_conn = sqlite3.connect(new_path)
        new_reviews = screening_reviews(new_conn)
        new_resolutions = screening_resolutions(new_conn)
        new_conn.close()
        old_reviews: dict[str, dict[str, str]] = {}
        old_resolutions: dict[str, dict[str, str]] = {}
        if old_path and old_path.exists():
            old_conn = sqlite3.connect(old_path)
            old_reviews = screening_reviews(old_conn)
            old_resolutions = screening_resolutions(old_conn)
            old_conn.close()
        for short_title, review in new_reviews.items():
            is_new = short_title not in old_reviews
            review_rows.append((short_title, review, is_new))
            if is_new:
                warnings.append(
                    "clinical screening review required: "
                    f"{short_title} ({review['label']}; {review['signal']})"
                )
        for short_title, resolution in new_resolutions.items():
            is_new = short_title not in old_resolutions
            resolution_rows.append((short_title, resolution, is_new))
            if is_new:
                warnings.append(
                    "clinical screening review resolved: "
                    f"{short_title} ({resolution['label']})"
                )

    lines = [
        "## TCIA SQLite change report",
        "",
        "Generated "
        + datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        + ". Additions are compared with the previously published release.",
        "",
        "| Asset | Table/view | Previous | New | Added | Removed | Modified | Severity |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    if baseline_fingerprint:
        lines[3:3] = [f"Baseline release fingerprint: `{baseline_fingerprint}`.", ""]
    for row in comparison_rows:
        previous = "baseline" if row["old"] is None else f"{row['old']:,}"
        lines.append(
            f"| {row['asset']} | `{row['table']}` | {previous} | "
            f"{row['new']:,} | {row['added']:,} | {row['removed']:,} | "
            f"{row['modified']:,} | {row['severity']} |"
        )
    if review_rows:
        lines.extend(
            [
                "",
                "### Clinical screening review queue",
                "",
                "| Dataset | New review | Cancer label | Signal | "
                "Imaging subjects | Inferred rows applied | "
                "Subjects suppressed |",
                "| --- | --- | --- | --- | ---: | ---: | ---: |",
            ]
        )
        for short_title, review, is_new in review_rows:
            lines.append(
                f"| `{short_title}` | {'yes' if is_new else 'no'} | "
                f"{review['label']} | `{review['signal']}` | "
                f"{review['candidate_subjects']} | "
                f"{review['subjects_applied']} | "
                f"{review['subjects_suppressed']} |"
            )
    if resolution_rows:
        lines.extend(
            [
                "",
                "### Curated clinical screening resolutions",
                "",
                "| Dataset | New resolution | Cancer label | Resolution | "
                "Subjects inferred | Evidence |",
                "| --- | --- | --- | --- | ---: | --- |",
            ]
        )
        for short_title, resolution, is_new in resolution_rows:
            lines.append(
                f"| `{short_title}` | {'yes' if is_new else 'no'} | "
                f"{resolution['label']} | `{resolution['reason']}` | "
                f"{resolution['subjects_applied']} | "
                f"{resolution['evidence']} |"
            )
    if detail_blocks:
        lines.extend(["", "### Newly added identifiers", ""])
        lines.extend(block + "\n" for block in detail_blocks)
    if primary_key_migrations:
        lines.extend([
            "", "### One-to-one primary-key migrations", "",
            "Rows are paired only when their semantic non-key payload is "
            "identical. Opaque CDA, inherited-fact, WordPress-inference, and "
            "official-clinical identity migrations are reported here but "
            "excluded from the semantic gate; all other pairs remain gated.", "",
        ])
        for migration in primary_key_migrations[:args.max_items]:
            old_key = format_key(value for _, value in migration["old_primary_key"])
            new_key = format_key(value for _, value in migration["new_primary_key"])
            lines.append(
                f"- `{migration['artifact']}.{migration['table']}`: "
                f"`{old_key}` -> `{new_key}`"
            )
    if baseline_modes:
        lines.extend(["", "### Component baseline modes", ""])
        for baseline in baseline_modes:
            lines.append(
                f"- `{baseline['component']}`: `{baseline['reason']}`; "
                f"`{baseline['gating_disposition']}`; prior "
                f"`{baseline['prior_release_fingerprint']}`"
            )
    if not warnings:
        lines.extend(["", "No monitored additions or new review flags."])
    if unexplained_high:
        lines.extend(["", "### Unexplained high-severity semantic changes", ""])
        lines.extend(f"- `{item}`" for item in unexplained_high)
    if geometry_refreshes:
        lines.extend(["", "### Accepted geometry refresh changes", ""])
        public_refreshes = sum(
            item.get("artifact") == "public_non_dicom"
            for item in geometry_refreshes
        )
        participant_refreshes = sum(
            item.get("artifact") == "participant_inventory"
            for item in geometry_refreshes
        )
        lines.append(
            f"- {public_refreshes:,} public asset rows and "
            f"{participant_refreshes:,} derived participant summary rows were "
            "accepted as verified geometry-only scope transitions."
        )
    if predecessor_links:
        lines.extend(["", "### Accepted predecessor release links", ""])
        for link in predecessor_links:
            lines.append(
                f"- `{link['release_tag']}` / "
                f"`{link['release_fingerprint']}`: "
                f"{link['active_revision_count']:,} exact active revisions; "
                f"source health `{link['source_health']}`."
            )
    if malformed_explanations or duplicates or unused:
        lines.extend(["", "### Invalid or unused semantic explanations", ""])
        lines.extend(f"- malformed: `{item}`" for item in malformed_explanations)
        lines.extend(f"- duplicate match: `{item}`" for item in duplicates)
        lines.extend(f"- unused: `{item}`" for item in unused)
    semantic_payload: dict[str, object] = {
        "schema_version": 2,
        "baseline_release_fingerprint": baseline_fingerprint,
        "comparisons": comparison_rows,
        "warnings": warnings,
        "unexplained_high_severity": unexplained_high,
        "unexplained_high_severity_changes": unexplained_changes,
        "semantic_changes": high_changes,
        "accepted_geometry_refreshes": geometry_refreshes,
        "accepted_predecessor_links": predecessor_links,
        "accepted_predecessor_link_changes": predecessor_changes,
        "primary_key_migrations": primary_key_migrations,
        "baseline_modes": baseline_modes,
        "semantic_explanations": {
            "consumed_effect_ids": sorted(consumed),
            "duplicate_matches": sorted(duplicates),
            "malformed_effects": sorted(malformed_explanations),
            "unused_effect_ids": unused,
        },
    }
    summary: dict[str, object] = {
        **semantic_payload,
        "generated_at_utc": getattr(args, "generated_at_utc", None)
        or datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    }
    summary["report_sha256"] = hashlib.sha256(
        json.dumps(semantic_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return "\n".join(lines).rstrip() + "\n", warnings, summary


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--existing-report",
        help="Replay semantic explanations against an existing JSON change report without rebuilding artifacts.",
    )
    for name in PROFILES:
        parser.add_argument(f"--{name}-new")
        parser.add_argument(f"--{name}-old")
    parser.add_argument("--markdown-out")
    parser.add_argument("--json-out")
    parser.add_argument(
        "--baseline-fingerprint",
        help="Exact prior published bundle fingerprint used for comparison.",
    )
    parser.add_argument("--max-items", type=int, default=20)
    parser.add_argument("--github-actions", action="store_true")
    parser.add_argument(
        "--geometry-refresh-report",
        help="Geometry seed comparison report used for strict safe-invalidation classification.",
    )
    parser.add_argument("--fail-on-unexplained-high", action="store_true")
    parser.add_argument(
        "--explanations-db",
        help="Correction registry containing exact approved semantic effects.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.existing_report:
        if not args.explanations_db:
            print("error: --existing-report requires --explanations-db")
            return 1
        try:
            summary = json.loads(Path(args.existing_report).read_text(encoding="utf-8"))
            high_changes = list(summary.get("semantic_changes") or [])
            allowed_artifacts = {str(item["artifact"]) for item in high_changes}
            # A compared artifact with no changes must still reject unused approvals.
            allowed_artifacts.update(
                ARTIFACT_IDS[row["asset"]] for row in summary.get("comparisons", [])
                if row.get("asset") in ARTIFACT_IDS
            )
            explanations, aggregate_explanations, malformed = load_explanations(
                Path(args.explanations_db), allowed_artifacts=allowed_artifacts,
            )
            accepted = {
                explanation_identity(item)
                for item in (summary.get("accepted_geometry_refreshes") or [])
            }
            accepted.update(
                explanation_identity(item)
                for item in (summary.get("accepted_predecessor_link_changes") or [])
            )
            consumed, duplicates, unexplained, unused = match_semantic_explanations(
                high_changes, explanations, aggregate_explanations,
                accepted_identities=accepted,
            )
            summary["unexplained_high_severity"] = [
                f"{item['artifact']}.{item['table']}: {item['change_kind']} "
                + "/".join(str(value) for _, value in item["primary_key"])
                for item in unexplained
            ]
            summary["unexplained_high_severity_changes"] = unexplained
            summary["semantic_explanations"] = {
                "consumed_effect_ids": consumed,
                "duplicate_matches": duplicates,
                "malformed_effects": sorted(malformed),
                "unused_effect_ids": unused,
            }
            summary.setdefault("baseline_release_fingerprint", "")
            summary.setdefault("accepted_predecessor_links", [])
            summary.setdefault("accepted_predecessor_link_changes", [])
            semantic_payload = {
                key: summary[key] for key in (
                    "schema_version", "baseline_release_fingerprint",
                    "comparisons", "warnings",
                    "unexplained_high_severity",
                    "unexplained_high_severity_changes", "semantic_changes",
                    "accepted_geometry_refreshes", "accepted_predecessor_links",
                    "accepted_predecessor_link_changes", "primary_key_migrations",
                    "baseline_modes", "semantic_explanations",
                )
            }
            summary["report_sha256"] = hashlib.sha256(
                json.dumps(
                    semantic_payload, sort_keys=True, separators=(",", ":")
                ).encode("utf-8")
            ).hexdigest()
            output = Path(args.json_out or args.existing_report)
            output.write_text(
                json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
        except (KeyError, TypeError, ValueError, OSError, sqlite3.Error, json.JSONDecodeError) as exc:
            print(f"error: {exc}")
            return 1
        errors = summary["semantic_explanations"]
        if (
            summary["unexplained_high_severity"]
            or errors["duplicate_matches"] or errors["malformed_effects"]
            or errors["unused_effect_ids"]
        ):
            print("error: semantic changes lack an exact one-to-one approved explanation")
            return 2
        print(f"report_sha256={summary['report_sha256']}")
        return 0
    try:
        markdown, warnings, summary = build_report(args)
    except (RuntimeError, OSError, sqlite3.Error) as exc:
        print(f"error: {exc}")
        return 1
    print(markdown, end="")
    if args.markdown_out:
        path = Path(args.markdown_out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(markdown, encoding="utf-8")
    if args.json_out:
        path = Path(args.json_out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if args.github_actions:
        for warning_text in warnings:
            print(
                "::warning title=TCIA metadata review::"
                + github_escape(warning_text)
            )
    explanation_errors = summary["semantic_explanations"]
    if args.fail_on_unexplained_high and (
        summary["unexplained_high_severity"]
        or explanation_errors["duplicate_matches"]
        or explanation_errors["malformed_effects"]
        or explanation_errors["unused_effect_ids"]
    ):
        print("error: semantic changes lack an exact one-to-one approved explanation")
        return 2
    eyeball = summary.get("report_sha256")
    print(f"report_sha256={eyeball}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
