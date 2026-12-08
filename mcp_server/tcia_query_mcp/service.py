"""Read-only TCIA snapshot query service for the MCP server.

The service intentionally exposes typed operations over the documented agent
views instead of accepting arbitrary SQL from clients.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from base64 import urlsafe_b64decode, urlsafe_b64encode
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit, unquote

from scripts.tcia_current_collection_dicom import OPEN_LEVELS, is_public_manifest
from scripts.tcia_download_requirements import CONTRACT_VERSION, resolve_download, software_catalog


CONTROLLED_ACCESS_POLICY_URL = (
    "https://www.cancerimagingarchive.net/nih-controlled-data-access-policy/"
)
ANNOTATION_LABELS = {
    "annotation",
    "annotations",
    "image annotation",
    "image annotations",
    "rtstruct",
    "seg",
    "sr",
    "segmentation",
    "segmentations",
    "classification",
    "classifications",
    "measurement",
    "measurements",
    "fiducial",
    "fiducials",
    "label",
    "labels",
    "radiotherapy structure set",
}
ANNOTATION_FREE_TEXT_PATTERN = re.compile(
    r"\b(?:image\s+annotations?|radiotherapy\s+structure\s+sets?|rtstruct|"
    r"segmentations?|classifications?|measurements?|fiducials?|labels?|seg|sr)\b",
    re.IGNORECASE,
)
NON_DICOM_ANNOTATION_ROLES = {
    "annotation",
    "annotation_snapshot",
    "segmentation",
}
DEFAULT_LIMIT = 25
MAX_LIMIT = 200
V2_RELEASE_TAG = "tcia-metadata-v2-latest"
REQUIRED_PUBLIC_QUERY_OBJECTS = {
    "tcia_snapshot.sqlite.gz": (
        "agent_dataset_access_summary",
        "agent_current_downloads",
        "agent_dataset_versions",
        "agent_dataset_v1_releases",
        "agent_datacite_dois",
        "agent_tcia_publications",
        "agent_dataset_impact",
    ),
    "participant_inventory.sqlite.gz": (
        "participants",
        "participant_identifiers",
        "participant_assets",
        "agent_participant_search",
        "agent_participant_identifiers",
        "agent_participant_assets",
        "agent_dataset_assets_without_participant_crosswalk",
        "agent_participant_link_issues",
        "participant_inventory_sources",
    ),
    "controlled_access_metadata.sqlite.gz": (
        "agent_controlled_dataset_summary",
        "agent_controlled_files",
    ),
    "clinical_metadata.sqlite.gz": (
        "agent_clinical_dataset_summary",
        "agent_clinical_subjects",
        "agent_clinical_all_subjects",
        "agent_clinical_facts",
        "agent_clinical_conflicts",
    ),
    "public_non_dicom_metadata.sqlite.gz": (
        "agent_public_non_dicom_assets",
        "agent_public_non_dicom_asset_participants",
        "agent_public_non_dicom_review_issues",
    ),
}


class TciaServiceError(RuntimeError):
    """Base exception for expected TCIA MCP service failures."""

    code = "tcia_service_error"
    status_code = 422
    retryable = False


class InvalidRequestError(TciaServiceError):
    """Raised when caller input violates the public query contract."""

    code = "invalid_request"
    status_code = 422


class NotFoundError(TciaServiceError):
    """Raised when a requested public entity is absent."""

    code = "not_found"
    status_code = 404


class ServiceUnavailableError(TciaServiceError):
    """Raised when required local snapshot artifacts are unavailable."""

    code = "service_unavailable"
    status_code = 503
    retryable = True


class SnapshotNotFoundError(ServiceUnavailableError):
    """Raised when a configured SQLite snapshot path is unavailable."""


class ClosingConnection(sqlite3.Connection):
    """SQLite context manager that commits/rolls back and then closes."""

    def __exit__(self, exc_type, exc_value, traceback) -> bool:
        try:
            return bool(super().__exit__(exc_type, exc_value, traceback))
        finally:
            self.close()


def default_skill_root() -> Path:
    return Path(__file__).resolve().parents[2]


def coerce_limit(value: Any, default: int = DEFAULT_LIMIT, maximum: int = MAX_LIMIT) -> int:
    """Validate a public row limit without silently changing caller intent."""
    if value is None:
        return default
    try:
        limit = int(value)
    except (TypeError, ValueError):
        raise InvalidRequestError(f"limit must be an integer from 1 to {maximum}") from None
    if isinstance(value, float) and not value.is_integer():
        raise InvalidRequestError(f"limit must be an integer from 1 to {maximum}")
    if limit < 1 or limit > maximum:
        raise InvalidRequestError(f"limit must be between 1 and {maximum}")
    return limit


def _cursor_fingerprint(filters: dict[str, Any]) -> str:
    payload = json.dumps(filters, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(payload.encode("utf-8")).hexdigest()[:16]


def decode_cursor(cursor: Any, filters: dict[str, Any]) -> int:
    """Decode an opaque offset cursor bound to the current immutable query."""
    if cursor in (None, ""):
        return 0
    try:
        padded = str(cursor) + "=" * (-len(str(cursor)) % 4)
        payload = json.loads(urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except (ValueError, TypeError, UnicodeError, json.JSONDecodeError):
        raise InvalidRequestError("cursor is invalid; restart the query without cursor") from None
    if payload.get("v") != 1 or payload.get("q") != _cursor_fingerprint(filters):
        raise InvalidRequestError("cursor does not match this query; restart without cursor")
    offset = payload.get("o")
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise InvalidRequestError("cursor is invalid; restart the query without cursor")
    return offset


def encode_cursor(offset: int, filters: dict[str, Any]) -> str:
    payload = {"v": 1, "o": offset, "q": _cursor_fingerprint(filters)}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def page_envelope(
    item_key: str,
    rows: list[Any],
    *,
    limit: int,
    offset: int,
    cursor_filters: dict[str, Any],
) -> dict[str, Any]:
    has_more = len(rows) > limit
    page = rows[:limit]
    return {
        item_key: page,
        "count": len(page),
        "limit": limit,
        "has_more": has_more,
        "truncated": has_more,
        "next_cursor": encode_cursor(offset + limit, cursor_filters) if has_more else None,
    }


def pagination_filters(filters: dict[str, Any]) -> dict[str, Any]:
    """Return canonical filters that define cursor identity."""
    return {
        key: value
        for key, value in filters.items()
        if key != "cursor" and value not in (None, "", [], ())
    }


def is_truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y", "on"}
    return False


def as_list(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple, set)):
        return [str(item) for item in value if str(item).strip()]
    return [str(value)]


def parse_json_array(value: Any) -> list[Any]:
    if value in (None, ""):
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            loaded = json.loads(value)
        except json.JSONDecodeError:
            return [item.strip() for item in value.split(";") if item.strip()]
        if isinstance(loaded, list):
            return loaded
        if loaded in (None, False, ""):
            return []
        return [loaded]
    return [value]


def parse_json_object(value: Any) -> dict[str, Any]:
    if not isinstance(value, str) or not value:
        return value if isinstance(value, dict) else {}
    try:
        loaded = json.loads(value)
    except json.JSONDecodeError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def parse_comma_values(value: Any) -> list[str]:
    if value in (None, ""):
        return []
    return [item.strip() for item in str(value).split(",") if item.strip()]


def parse_multi_values(value: Any) -> list[str]:
    """Normalize comma-aggregated rows whose source fields may use semicolons."""
    if value in (None, ""):
        return []
    return list(
        dict.fromkeys(
            item.strip() for item in re.split(r"[,;]", str(value)) if item.strip()
        )
    )


def parse_optional_int(value: Any) -> int | None:
    """Normalize optional numeric source fields for strict public response models."""
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def normalize_row(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    output: dict[str, Any] = dict(row)
    for key in (
        "download_types",
        "data_types",
        "file_types",
        "external_resources",
        "external_resource_labels",
        "download_data_types",
        "download_file_types",
        "cancer_types",
        "cancer_locations",
        "species",
        "source_collections",
        "licenses",
        "program",
        "controlled_download_titles",
        "controlled_license_labels",
        "controlled_download_ids",
        "controlled_download_urls",
        "version_downloads",
    ):
        if key in output:
            output[key] = parse_json_array(output[key])
    for key in (
        "hidden",
        "controlled_access",
        "noncommercial_license",
        "has_tcia_clinical_download",
        "has_external_clinical_resource",
    ):
        if key in output and output[key] in (0, 1):
            output[key] = bool(output[key])
    for key in (
        "subjects",
        "studies",
        "series",
        "images",
        "current_download_count",
        "controlled_download_count",
        "noncontrolled_download_count",
        "open_noncommercial_download_count",
    ):
        if key in output:
            output[key] = parse_optional_int(output[key])
    return output


def compact_dataset(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = normalize_row(row)
    return {
        "short_title": data.get("short_title"),
        "title": data.get("title"),
        "dataset_type": data.get("dataset_type"),
        "doi": data.get("doi"),
        "tcia_page": data.get("link"),
        "date_updated": data.get("date_updated"),
        "current_version_number": data.get("current_version_number"),
        "license_status": data.get("license_status"),
        "resolved_access_level": data.get("resolved_access_level", data.get("access_level")),
        "current_download_count": data.get("current_download_count"),
        "subjects": data.get("subjects"),
        "data_categories": data.get("download_types") or [],
        "download_data_types": data.get("download_data_types") or [],
        "download_file_types": data.get("download_file_types") or [],
        "external_resource_labels": data.get("external_resource_labels") or [],
        "cancer_types": data.get("cancer_types") or [],
        "cancer_locations": data.get("cancer_locations") or [],
        "species": data.get("species") or [],
        "source_collections": data.get("source_collections") or [],
    }


def compact_datacite(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    return {
        "doi": str(data.get("doi") or ""),
        "tcia_short_name": data.get("tcia_short_name"),
        "title": data.get("title"),
        "creators": parse_json_array(data.get("creators")),
        "publisher": data.get("publisher"),
        "publication_year": data.get("publication_year"),
        "version": data.get("version"),
        "resource_type": data.get("resource_type"),
        "resource_type_general": data.get("resource_type_general"),
        "url": data.get("url"),
        "state": data.get("state"),
        "created": data.get("created"),
        "updated": data.get("updated"),
        "citation_count": int(data.get("citation_count") or 0),
        "view_count": int(data.get("view_count") or 0),
        "download_count": int(data.get("download_count") or 0),
        "reference_count": int(data.get("reference_count") or 0),
    }


def compact_publication(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    return {
        "rec_number": str(data.get("rec_number") or ""),
        "ref_type": data.get("ref_type"),
        "title": data.get("title"),
        "authors": parse_json_array(data.get("authors")),
        "first_author": data.get("first_author"),
        "journal": data.get("journal"),
        "year": data.get("year"),
        "doi": data.get("doi"),
        "pmid": data.get("pmid"),
        "accession_num": data.get("accession_num"),
        "keywords": parse_json_array(data.get("keywords")),
        "abstract": data.get("abstract"),
        "notes": data.get("notes"),
        "linked_tcia_dataset_dois": parse_json_array(data.get("linked_tcia_dataset_dois")),
        "remote_database_name": data.get("remote_database_name"),
    }


def datacite_creator_names(metadata: dict[str, Any]) -> list[str]:
    return [
        str(creator.get("name") or "").strip()
        for creator in metadata.get("creators") or []
        if isinstance(creator, dict) and str(creator.get("name") or "").strip()
    ]


def format_datacite_citation(metadata: dict[str, Any], style: str) -> str:
    requested = style.strip().lower().replace("_", "-")
    aliases = {"chicago": "chicago-author-date", "bib": "bibtex"}
    requested = aliases.get(requested, requested)
    allowed = {"apa", "vancouver", "chicago-author-date", "bibtex", "ris"}
    if requested not in allowed:
        raise InvalidRequestError(
            "citation_style must be one of: apa, vancouver, chicago-author-date, bibtex, ris"
        )
    creators = datacite_creator_names(metadata)
    author_text = "; ".join(creators) if creators else str(metadata.get("publisher") or "TCIA")
    title = str(metadata.get("title") or "Untitled TCIA dataset")
    year = str(metadata.get("publication_year") or "n.d.")
    publisher = str(metadata.get("publisher") or "The Cancer Imaging Archive")
    version = str(metadata.get("version") or "").strip()
    doi = str(metadata.get("doi") or "").strip()
    doi_url = f"https://doi.org/{doi}" if doi else str(metadata.get("url") or "")
    version_text = f" (Version {version})" if version else ""
    if requested == "apa":
        return f"{author_text}. ({year}). {title}{version_text} [Data set]. {publisher}. {doi_url}".strip()
    if requested == "vancouver":
        return f"{author_text}. {title}{version_text} [dataset]. {publisher}; {year}. {doi_url}".strip()
    if requested == "chicago-author-date":
        return f'{author_text}. {year}. "{title}."{version_text} {publisher}. {doi_url}'.strip()
    if requested == "ris":
        lines = ["TY  - DATA"]
        lines.extend(f"AU  - {name}" for name in creators)
        lines.extend([f"TI  - {title}", f"PY  - {year}", f"PB  - {publisher}"])
        if version:
            lines.append(f"ET  - {version}")
        if doi:
            lines.append(f"DO  - {doi}")
        if doi_url:
            lines.append(f"UR  - {doi_url}")
        lines.append("ER  -")
        return "\n".join(lines)
    key_base = re.sub(r"[^A-Za-z0-9]+", "", (creators[0] if creators else "TCIA").split(",")[0])
    cite_key = f"{key_base or 'TCIA'}{year}"
    fields = [
        f"  author = {{{' and '.join(creators)}}}",
        f"  title = {{{title}}}",
        f"  publisher = {{{publisher}}}",
        f"  year = {{{year}}}",
    ]
    if version:
        fields.append(f"  version = {{{version}}}")
    if doi:
        fields.append(f"  doi = {{{doi}}}")
    if doi_url:
        fields.append(f"  url = {{{doi_url}}}")
    return "@dataset{" + cite_key + ",\n" + ",\n".join(fields) + "\n}"


def full_dataset(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    """Return the complete dataset summary for detail operations."""
    data = normalize_row(row)
    compact = compact_dataset(data)
    compact.update(
        {
            "hidden": data.get("hidden"),
            "licenses": data.get("licenses") or [],
            "access_level": data.get("access_level"),
            "controlled_access": data.get("controlled_access"),
            "noncommercial_license": data.get("noncommercial_license"),
            "controlled_download_count": data.get("controlled_download_count"),
            "noncontrolled_download_count": data.get("noncontrolled_download_count"),
            "data_types": data.get("data_types") or [],
            "download_types": data.get("download_types") or [],
            "external_resources": data.get("external_resources") or [],
            "has_tcia_clinical_download": data.get("has_tcia_clinical_download"),
            "has_external_clinical_resource": data.get("has_external_clinical_resource"),
            "program": data.get("program") or [],
            "summary": data.get("summary"),
            "abstract": data.get("abstract"),
            "detailed_description": data.get("detailed_description"),
            "controlled_access_policy_url": data.get("resolved_controlled_access_policy_url")
            or data.get("controlled_access_policy_url"),
        }
    )
    return compact


def compact_dataset_version(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = normalize_row(row)
    return {
        "short_title": data.get("short_title"),
        "title": data.get("title"),
        "dataset_type": data.get("dataset_type"),
        "doi": data.get("doi"),
        "tcia_page": data.get("link"),
        "date_updated": data.get("date_updated"),
        "current_version_number": data.get("current_version_number"),
        "subjects": data.get("subjects"),
        "hidden": data.get("hidden"),
        "version_id": data.get("version_id"),
        "version_slug": data.get("version_slug"),
        "version_post_title": data.get("version_post_title"),
        "version_number": data.get("version_number"),
        "version_date": data.get("version_date"),
        "version_related_short_title": data.get("version_related_short_title"),
        "match_method": data.get("match_method"),
        "version_downloads": data.get("version_downloads"),
        "version_text": data.get("version_text"),
    }


def compact_v1_release(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = normalize_row(row)
    return {
        "short_title": data.get("short_title"),
        "title": data.get("title"),
        "dataset_type": data.get("dataset_type"),
        "doi": data.get("doi"),
        "tcia_page": data.get("link"),
        "date_updated": data.get("date_updated"),
        "current_version_number": data.get("current_version_number"),
        "subjects": data.get("subjects"),
        "hidden": data.get("hidden"),
        "v1_release_date": data.get("v1_release_date"),
        "v1_release_date_source": data.get("v1_release_date_source"),
        "version_id": data.get("version_id"),
        "version_slug": data.get("version_slug"),
        "version_post_title": data.get("version_post_title"),
        "version_related_short_title": data.get("version_related_short_title"),
        "match_method": data.get("match_method"),
    }


def compact_download(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = normalize_row(row)
    keys = ("software_requirement", "requirement_status", "download_method")
    contract = ({key: data[key] for key in keys} if all(key in data for key in keys)
                else resolve_download(data))
    return {
        "short_title": data.get("short_title"),
        "dataset_title": data.get("title"),
        "dataset_type": data.get("dataset_type"),
        "download_id": data.get("download_id"),
        "download_title": data.get("download_title") or data.get("download_label"),
        "download_url": data.get("download_url"),
        "search_url": data.get("search_url"),
        "download_types": data.get("download_types") or [],
        "data_types": data.get("data_types") or [],
        "file_types": data.get("file_types") or [],
        "external_resources": data.get("external_resources") or [],
        "access_level": data.get("access_level"),
        "controlled_access": data.get("controlled_access"),
        "noncommercial_license": data.get("noncommercial_license"),
        "license_label": data.get("license_label"),
        "license_url": data.get("license_url"),
        "requirements_label": data.get("requirements_label"),
        "requirements_text": data.get("requirements_text"),
        "requirements_url": data.get("requirements_url"),
        **contract,
        "download_size": data.get("download_size"),
        "download_size_unit": data.get("download_size_unit"),
        "subjects": data.get("subjects"),
        "studies": data.get("studies"),
        "series": data.get("series"),
        "images": data.get("images"),
        "controlled_access_policy_url": data.get("controlled_access_policy_url"),
        "route_system": data.get("route_system"),
        "route_manifest_kind": data.get("route_manifest_kind"),
        "metadata_artifact_kind": data.get("metadata_artifact_kind"),
    }


def compact_controlled_file(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = normalize_row(row)
    return {
        "short_title": data.get("short_title"),
        "dataset_type": data.get("dataset_type"),
        "title": data.get("title"),
        "doi": data.get("doi"),
        "route_system": data.get("route_system"),
        "download_id": data.get("download_id"),
        "download_title": data.get("download_title") or data.get("download_label"),
        "access_level": data.get("access_level"),
        "controlled_access_policy_url": data.get("controlled_access_policy_url"),
        "license_label": data.get("license_label"),
        "drs_uri": data.get("drs_uri"),
        "file_id": data.get("file_id"),
        "file_name": data.get("file_name"),
        "file_type": data.get("file_type"),
        "file_format": data.get("file_format"),
        "file_size_bytes": data.get("file_size_bytes"),
        "file_size_basis": data.get("file_size_basis", "unknown"),
        "download_size_bytes": data.get("download_size_bytes"),
        "download_size_label": data.get("download_size_label"),
        "checksum": data.get("checksum"),
        "checksum_algorithm": data.get("checksum_algorithm"),
        "study_name": data.get("study_name"),
        "study_accession": data.get("study_accession"),
        "participant_id": data.get("participant_id"),
        "patient_id": data.get("patient_id"),
        "patient_sex": data.get("patient_sex"),
        "diagnosis": data.get("diagnosis"),
        "image_modality": data.get("image_modality"),
        "modality": data.get("modality"),
        "body_part_examined": data.get("body_part_examined"),
        "study_instance_uid": data.get("study_instance_uid"),
        "series_instance_uid": data.get("series_instance_uid"),
        "series_description": data.get("series_description"),
        "manufacturer": data.get("manufacturer"),
        "source_manifest_url": data.get("source_manifest_url"),
        "source_metadata_url": data.get("source_metadata_url"),
    }


def compact_nifti_summary(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = normalize_row(row)
    return {
        "short_title": data.get("short_title"),
        "title": data.get("title"),
        "dataset_type": data.get("dataset_type"),
        "nifti_downloads": data.get("nifti_downloads"),
        "nifti_files": data.get("nifti_files"),
        "non_dicom_files": data.get("non_dicom_files"),
        "sidecar_files": data.get("sidecar_files"),
        "package_metadata_files": data.get("package_metadata_files"),
        "radiology_series_rows": data.get("radiology_series_rows"),
        "mr_files": data.get("mr_files"),
        "ct_files": data.get("ct_files"),
        "derived_radiology_rows": data.get("derived_radiology_rows"),
        "derived_objects": data.get("derived_objects"),
        "linked_derived_objects": data.get("linked_derived_objects"),
        "subject_ids": data.get("subject_ids"),
        "study_ids": data.get("study_ids"),
        "series_ids": data.get("series_ids"),
        "download_ids": data.get("download_ids"),
        "download_labels": data.get("download_labels"),
        "package_file_rows": data.get("package_file_rows"),
        "aspera_root_sums_rows": data.get("aspera_root_sums_rows"),
    }


def compact_nifti_file(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = normalize_row(row)
    return {
        "short_title": data.get("short_title"),
        "dataset_type": data.get("dataset_type"),
        "download_id": data.get("download_id") or data.get("download_ids"),
        "file_name": data.get("file_name"),
        "package_path": data.get("package_path"),
        "subject_id": data.get("subject_id") or data.get("PatientID"),
        "procedure_id": data.get("procedure_id"),
        "study_id": data.get("study_id"),
        "study_instance_uid": data.get("study_instance_uid") or data.get("StudyInstanceUID"),
        "study_id_source": data.get("study_id_source"),
        "series_id": data.get("series_id"),
        "series_instance_uid": data.get("series_instance_uid") or data.get("SeriesInstanceUID"),
        "series_id_source": data.get("series_id_source"),
        "source_doi": data.get("source_doi") or data.get("source_DOI"),
        "modality": data.get("modality") or data.get("Modality"),
        "body_part_examined": data.get("body_part_examined") or data.get("BodyPartExamined"),
        "study_date": data.get("study_date") or data.get("StudyDate"),
        "series_date": data.get("series_date") or data.get("SeriesDate"),
        "study_description": data.get("study_description") or data.get("StudyDescription"),
        "series_description": data.get("series_description") or data.get("SeriesDescription"),
        "manufacturer": data.get("manufacturer") or data.get("Manufacturer"),
        "manufacturer_model_name": data.get("manufacturer_model_name") or data.get("ManufacturerModelName"),
        "rows": data.get("rows") or data.get("Rows"),
        "columns": data.get("columns") or data.get("Columns"),
        "number_of_slices": data.get("number_of_slices"),
        "pixel_spacing_row_mm": data.get("pixel_spacing_row_mm") or data.get("PixelSpacing_row_mm"),
        "pixel_spacing_col_mm": data.get("pixel_spacing_col_mm") or data.get("PixelSpacing_col_mm"),
        "slice_thickness_mm": data.get("slice_thickness_mm") or data.get("SliceThickness"),
        "object_type": data.get("object_type"),
        "is_derived_object": data.get("is_derived_object"),
        "quality_flag_json": data.get("quality_flag_json"),
    }


def compact_nifti_derived(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = normalize_row(row)
    return {
        "short_title": data.get("short_title"),
        "dataset_type": data.get("dataset_type"),
        "derived_object_id": data.get("derived_object_id"),
        "file_name": data.get("file_name"),
        "package_path": data.get("package_path"),
        "file_ext": data.get("file_ext"),
        "derived_object_type": data.get("derived_object_type"),
        "segmentation_representation": data.get("segmentation_representation"),
        "segmentation_type": data.get("segmentation_type"),
        "total_segments": data.get("total_segments"),
        "algorithm_type": data.get("algorithm_type"),
        "algorithm_name": data.get("algorithm_name"),
        "source_non_dicom_file_id": data.get("source_non_dicom_file_id"),
        "source_nifti_volume_id": data.get("source_nifti_volume_id"),
        "source_nifti_volume_file_name": data.get("source_nifti_volume_file_name"),
        "source_nifti_volume_package_path": data.get("source_nifti_volume_package_path"),
        "source_dicom_series_instance_uid": data.get("source_dicom_series_instance_uid"),
        "source_dicom_study_instance_uid": data.get("source_dicom_study_instance_uid"),
        "reference_role": data.get("reference_role"),
        "inference_method": data.get("inference_method"),
        "confidence": data.get("confidence"),
        "evidence_json": data.get("evidence_json"),
    }


def compact_nifti_characteristic(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = normalize_row(row)
    return {
        "short_title": data.get("short_title"),
        "dataset_type": data.get("dataset_type"),
        "download_ids": data.get("download_ids"),
        "subject_id": data.get("subject_id"),
        "file_name": data.get("file_name"),
        "package_path": data.get("package_path"),
        "object_role": data.get("object_role"),
        "associated_imaging_modality": data.get("associated_imaging_modality"),
        "imaging_modality_relationship": data.get("imaging_modality_relationship"),
        "study_id": data.get("study_id"),
        "study_id_source": data.get("study_id_source"),
        "study_date": data.get("study_date"),
        "series_date": data.get("series_date"),
        "series_id": data.get("series_id"),
        "series_description": data.get("series_description"),
        "segmentation_representation": data.get("segmentation_representation"),
        "source_nifti_volume_id": data.get("source_nifti_volume_id"),
        "source_nifti_volume_file_name": data.get("source_nifti_volume_file_name"),
        "source_dataset_short_title": data.get("source_dataset_short_title"),
        "source_access_level": data.get("source_access_level"),
        "source_dicom_series_instance_uid": data.get("source_dicom_series_instance_uid"),
        "source_dicom_study_instance_uid": data.get("source_dicom_study_instance_uid"),
        "alternate_dicom_seg_series_instance_uid": data.get(
            "alternate_dicom_seg_series_instance_uid"
        ),
        "alternate_dicom_seg_study_instance_uid": data.get(
            "alternate_dicom_seg_study_instance_uid"
        ),
        "alternate_dicom_representation_count": data.get(
            "alternate_dicom_representation_count"
        ),
        "source_reference_count": data.get("source_reference_count"),
        "reference_inference_method": data.get("reference_inference_method"),
        "reference_confidence": data.get("reference_confidence"),
        "classification_source": data.get("classification_source"),
        "classification_confidence": data.get("classification_confidence"),
        "wordpress_download_id": data.get("wordpress_download_id"),
        "wordpress_download_types": data.get("wordpress_download_types"),
        "wordpress_data_types": data.get("wordpress_data_types"),
        "wordpress_file_types": data.get("wordpress_file_types"),
        "file_metadata_sources": data.get("file_metadata_sources"),
    }


def compact_nifti_review_issue(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = normalize_row(row)
    return {
        "review_issue_id": data.get("review_issue_id"),
        "short_title": data.get("short_title"),
        "issue_code": data.get("issue_code"),
        "severity": data.get("severity"),
        "status": data.get("status"),
        "affected_files": data.get("affected_files"),
        "review_scope": data.get("review_scope"),
        "description": data.get("description"),
        "evidence_json": data.get("evidence_json"),
    }


def compact_package_file(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = normalize_row(row)
    return {
        "short_title": data.get("short_title"),
        "dataset_type": data.get("dataset_type"),
        "download_id": data.get("download_id"),
        "download_title": data.get("download_title") or data.get("download_label"),
        "source_url": data.get("source_url"),
        "package_path": data.get("package_path"),
        "file_name": data.get("file_name"),
        "file_ext": data.get("file_ext"),
        "file_role": data.get("file_role"),
        "bytes": data.get("bytes"),
        "checksum": data.get("checksum"),
        "checksum_algorithm": data.get("checksum_algorithm"),
        "inventory_source": data.get("inventory_source"),
        "inventory_status": data.get("inventory_status"),
        "modified_time": data.get("modified_time"),
    }


def compact_pathology_summary(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = normalize_row(row)
    return {
        "short_title": data.get("short_title"),
        "dataset_type": data.get("dataset_type"),
        "download_records": data.get("download_records"),
        "downloads_with_pathdb_collection": data.get("downloads_with_pathdb_collection"),
        "pathdb_collection_slide_count": data.get("pathdb_collection_slide_count"),
        "pathdb_collection_patient_count": data.get("pathdb_collection_patient_count"),
        "open_noncommercial_downloads": data.get("open_noncommercial_downloads"),
        "package_inventory_status": data.get("package_inventory_status"),
        "package_file_rows": data.get("package_file_rows"),
        "file_object_rows": data.get("file_object_rows"),
        "download_ids": data.get("download_ids"),
        "download_titles": data.get("download_titles"),
    }


def compact_pathology_file_object(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = normalize_row(row)
    return {
        "short_title": data.get("short_title"),
        "dataset_type": data.get("dataset_type"),
        "download_id": data.get("download_id"),
        "file_name": data.get("file_name"),
        "file_ext": data.get("file_ext"),
        "package_path": data.get("package_path"),
        "file_role": data.get("file_role"),
        "bytes": data.get("bytes"),
        "checksum": data.get("checksum"),
        "checksum_algorithm": data.get("checksum_algorithm"),
        "object_modality": data.get("object_modality"),
        "image_format": data.get("image_format"),
        "is_wsi": data.get("is_wsi"),
        "is_micrograph": data.get("is_micrograph"),
        "is_codex": data.get("is_codex"),
        "is_metadata": data.get("is_metadata"),
        "source_table": data.get("source_table"),
        "source_row_id": data.get("source_row_id"),
    }


def compact_clinical_summary(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    data["source_kinds"] = parse_comma_values(data.get("source_kinds"))
    return data


def compact_clinical_subject(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    data["source_kinds"] = parse_json_array(data.get("source_kinds"))
    for key in ("resolved_values_json", "resolved_sources_json", "conflicts_json"):
        if key in data:
            data[key.removesuffix("_json")] = parse_json_object(data.pop(key))
    for key in (
        "has_imaging",
        "primary_diagnosis_is_inferred",
        "primary_site_is_inferred",
    ):
        if data.get(key) in (0, 1):
            data[key] = bool(data[key])
    return data


def compact_clinical_fact(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    if "provenance_json" in data:
        data["provenance"] = parse_json_object(data.pop("provenance_json"))
    for key in ("is_inferred", "qc_excluded"):
        if data.get(key) in (0, 1):
            data[key] = bool(data[key])
    return data


def compact_clinical_conflict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    data["values_seen"] = parse_comma_values(data.get("values_seen"))
    data["source_kinds"] = parse_comma_values(data.get("source_kinds"))
    return data


def contains_all_label_values(values: list[Any], requested: list[str]) -> bool:
    if not requested:
        return True
    lowered = {str(value).strip().lower() for value in values if str(value).strip()}
    return all(item.strip().lower() in lowered for item in requested)


def snapshot_has_label(value: Any, label: str) -> bool:
    return contains_all_label_values(parse_json_array(value), [label])


def source_collections_mention(value: Any, short_title: str) -> bool:
    # WordPress can supply prose as well as lists. Keep hyphenated, dotted,
    # and underscored titles intact so a prefix never counts as a match.
    pattern = re.compile(rf"(?<![\w-])(?<!\w\.){re.escape(short_title)}(?![\w-]|\.\w)", re.IGNORECASE)
    return any(
        pattern.search(item) is not None
        for item in parse_json_array(value)
        if isinstance(item, str)
    )


def normalize_dataset_type(value: str, *, allow_both: bool = False) -> str:
    if isinstance(value, str):
        kind = " ".join(value.casefold().replace("_", " ").replace("-", " ").split())
        if kind in {"collection", "collections", "analysis result", "analysis results"}:
            return kind.removesuffix("s")
        if allow_both and kind == "both":
            return kind
    options = "both, collection, or analysis_result" if allow_both else "collection or analysis_result"
    raise InvalidRequestError(f"dataset_type must be {options}")


def json_text_values(row: dict[str, Any], keys: list[str]) -> list[str]:
    values: list[str] = []
    for key in keys:
        value = row.get(key)
        if isinstance(value, list):
            values.extend(str(item) for item in value)
        elif value not in (None, ""):
            values.append(str(value))
    return values


def safe_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def normalize_v2_row(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    output = dict(row)
    for key in list(output):
        value = output[key]
        if key.endswith("_json"):
            if isinstance(value, str):
                try:
                    output[key] = json.loads(value)
                except json.JSONDecodeError:
                    pass
        elif key in {
            "source_namespaces",
            "data_domains",
            "data_categories",
            "data_types",
            "modalities",
            "file_formats",
            "geometry_statuses",
            "managed_systems",
            "media_kinds",
            "imaging_domains",
            "object_roles",
        }:
            output[key] = parse_multi_values(value)
    return output


def public_asset_download(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    """Expose only a recognized public PathDB file route; retain raw source metadata."""
    data = normalize_v2_row(row)
    if (data.get("source_system") != "tcia_pathdb"
        or data.get("asset_granularity") != "file"
        or data.get("media_kind") != "whole_slide_image"
        or str(data.get("file_format") or "").casefold() == "dicom"
        or data.get("access_level") not in {None, "", "open", "public", "open_noncommercial"}
        or data.get("controlled_access") is True):
        return data
    try:
        source = urlsplit(str(data.get("source_url") or ""))
        if (source.scheme not in {"http", "https"}
            or source.hostname != "pathdb.cancerimagingarchive.net"
            or source.port is not None or source.username or source.password
            or source.query or source.fragment
            or not source.path.startswith(("/system/files/wsi/", "/index.php/system/files/wsi/"))):
            return data
        name = unquote(source.path.rsplit("/", 1)[-1])
        if (Path(name).suffix.casefold() not in {".svs", ".tif", ".tiff", ".ndpi", ".scn", ".bif"}
            or any(part in {".", ".."} for part in unquote(source.path).split("/"))
            or any(char in name for char in "/\\") or any(ord(c) < 32 for c in name)):
            return data
    except ValueError:
        return data
    data.update(
        imageUrl=urlunsplit(("https", source.hostname, source.path, "", "")),
        download_file_name=name,
        download_representation="public_pathology_slide_copy",
        download_access_basis="public_pathdb_file_inventory",
        access_level=data.get("access_level") or "open",
    )
    return data


class TciaQueryService:
    """Snapshot-backed TCIA query facade."""

    def __init__(
        self,
        snapshot_db: str | os.PathLike[str] | None = None,
        controlled_db: str | os.PathLike[str] | None = None,
        nifti_db: str | os.PathLike[str] | None = None,
        pathology_db: str | os.PathLike[str] | None = None,
        clinical_db: str | os.PathLike[str] | None = None,
        participant_db: str | os.PathLike[str] | None = None,
        public_non_dicom_db: str | os.PathLike[str] | None = None,
        bundle_manifest: str | os.PathLike[str] | None = None,
        skill_root: str | os.PathLike[str] | None = None,
        idc_metadata: Any = None,
    ) -> None:
        self._idc_metadata = idc_metadata
        self.skill_root = Path(skill_root) if skill_root else default_skill_root()
        v2_root = Path(
            os.environ.get("TCIA_V2_INSTALL_DIR", "")
            or self.skill_root / "cache" / V2_RELEASE_TAG
        )

        def preferred_v2(name: str) -> Path:
            candidate = v2_root / name
            legacy = self.skill_root / "cache" / name
            return candidate if candidate.exists() else legacy

        self.snapshot_db = Path(
            snapshot_db
            or os.environ.get("TCIA_SNAPSHOT_DB", "")
            or preferred_v2("tcia_snapshot.sqlite")
        )
        self.controlled_db = Path(
            controlled_db
            or os.environ.get("TCIA_CONTROLLED_ACCESS_METADATA_DB", "")
            or preferred_v2("controlled_access_metadata.sqlite")
        )
        legacy_root = v2_root / ".legacy-not-configured"
        self.nifti_db = Path(
            nifti_db
            or os.environ.get("TCIA_NIFTI_METADATA_DB", "")
            or legacy_root / "nifti_metadata.sqlite"
        )
        self.pathology_db = Path(
            pathology_db
            or os.environ.get("TCIA_PATHOLOGY_METADATA_DB", "")
            or legacy_root / "pathology_metadata.sqlite"
        )
        self.clinical_db = Path(
            clinical_db
            or os.environ.get("TCIA_CLINICAL_METADATA_DB", "")
            or preferred_v2("clinical_metadata.sqlite")
        )
        self.participant_db = Path(
            participant_db
            or os.environ.get("TCIA_PARTICIPANT_INVENTORY_DB", "")
            or v2_root / "participant_inventory.sqlite"
        )
        self.public_non_dicom_db = Path(
            public_non_dicom_db
            or os.environ.get("TCIA_PUBLIC_NON_DICOM_METADATA_DB", "")
            or v2_root / "public_non_dicom_metadata.sqlite"
        )
        self.bundle_manifest = Path(
            bundle_manifest
            or os.environ.get("TCIA_V2_BUNDLE_MANIFEST", "")
            or v2_root / "tcia_metadata_v2_bundle_manifest.json"
        )
        self.v2_install_state = self.bundle_manifest.with_name("tcia_metadata_v2_install.json")
        self._readiness_cache: tuple[
            tuple[tuple[str, int, int, int, int, int], ...], dict[str, Any] | str
        ] | None = None

    def _connect_snapshot(self) -> sqlite3.Connection:
        if not self.snapshot_db.exists():
            raise SnapshotNotFoundError(
                f"TCIA snapshot not found at {self.snapshot_db}. "
                "Run `python scripts/tcia_v2_bundle.py install --profile research_core` from the skill root."
            )
        conn = self._connect_read_only(self.snapshot_db)
        conn.create_function("tcia_has_label", 2, snapshot_has_label, deterministic=True)
        conn.create_function("tcia_source_collection", 2, source_collections_mention, deterministic=True)
        return conn

    def _connect_controlled(self) -> sqlite3.Connection:
        if not self.controlled_db.exists():
            raise SnapshotNotFoundError(
                f"Controlled-access metadata snapshot not found at {self.controlled_db}. "
                "Run `python scripts/tcia_v2_bundle.py install --profile research_detail` from the skill root."
            )
        return self._connect_read_only(self.controlled_db)

    def _connect_nifti(self) -> sqlite3.Connection:
        if not self.nifti_db.exists():
            raise SnapshotNotFoundError(
                f"NIfTI metadata snapshot not found at {self.nifti_db}. "
                "The standalone NIfTI artifact is retired; use the unified public non-DICOM V2 tools."
            )
        return self._connect_read_only(self.nifti_db)

    def _connect_pathology(self) -> sqlite3.Connection:
        if not self.pathology_db.exists():
            raise SnapshotNotFoundError(
                f"Pathology metadata snapshot not found at {self.pathology_db}. "
                "The standalone pathology artifact is retired; use the unified public non-DICOM V2 tools."
            )
        return self._connect_read_only(self.pathology_db)

    def _connect_clinical(self) -> sqlite3.Connection:
        if not self.clinical_db.exists():
            raise SnapshotNotFoundError(
                f"Clinical metadata snapshot not found at {self.clinical_db}. "
                "Run `python scripts/tcia_v2_bundle.py install --profile research_detail` from the skill root."
            )
        return self._connect_read_only(self.clinical_db)

    def _connect_participants(self) -> sqlite3.Connection:
        if not self.participant_db.exists():
            raise SnapshotNotFoundError(
                f"Participant Inventory not found at {self.participant_db}. "
                "Run `python scripts/tcia_v2_bundle.py install --profile research_core` from the skill root."
            )
        return self._connect_read_only(self.participant_db)

    def _connect_public_non_dicom(self) -> sqlite3.Connection:
        if not self.public_non_dicom_db.exists():
            raise SnapshotNotFoundError(
                f"Public non-DICOM metadata not found at {self.public_non_dicom_db}. "
                "Run `python scripts/tcia_v2_bundle.py install --profile research_detail` from the skill root."
            )
        return self._connect_read_only(self.public_non_dicom_db)

    def _connect_read_only(self, path: Path) -> sqlite3.Connection:
        """Open SQLite without write capability and bound lock waits."""
        uri = f"{path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(
            uri,
            uri=True,
            timeout=2.0,
            factory=ClosingConnection,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 2000")
        conn.execute("PRAGMA query_only = ON")
        return conn

    def _object_exists(self, conn: sqlite3.Connection, name: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = ? AND type IN ('table', 'view')",
            (name,),
        ).fetchone()
        return row is not None

    def _count_object(self, conn: sqlite3.Connection, name: str) -> int | None:
        if not self._object_exists(conn, name):
            return None
        return int(conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0])

    def _columns(self, conn: sqlite3.Connection, name: str) -> set[str]:
        if not self._object_exists(conn, name):
            return set()
        return {row["name"] for row in conn.execute(f"PRAGMA table_info({name})")}

    def _coalesce_expr(self, columns: set[str], preferred: list[str], default: str = "''") -> str:
        available = [column for column in preferred if column in columns]
        if not available:
            return default
        return "COALESCE(" + ", ".join(available + [default]) + ")"

    def _read_meta_table(self, conn: sqlite3.Connection, table: str) -> dict[str, Any]:
        if not self._object_exists(conn, table):
            return {}
        output: dict[str, Any] = {}
        for row in conn.execute(f"SELECT key, value FROM {table}"):
            try:
                output[row["key"]] = json.loads(row["value"])
            except (json.JSONDecodeError, TypeError):
                output[row["key"]] = row["value"]
        return output

    def _read_json_object(self, path: Path, label: str) -> dict[str, Any]:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ServiceUnavailableError(f"{label} is unreadable or malformed: {exc}") from None
        if not isinstance(payload, dict):
            raise ServiceUnavailableError(f"{label} must contain a JSON object")
        return payload

    def _installed_contract(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """Validate the cheap manifest/receipt identity and profile contract."""
        if not self.bundle_manifest.is_file() or not self.v2_install_state.is_file():
            missing = []
            if not self.bundle_manifest.is_file():
                missing.append("bundle manifest")
            if not self.v2_install_state.is_file():
                missing.append("install receipt")
            raise ServiceUnavailableError("Required V2 install metadata is unavailable: " + ", ".join(missing))
        manifest = self._read_json_object(self.bundle_manifest, "V2 bundle manifest")
        receipt = self._read_json_object(self.v2_install_state, "V2 install receipt")
        errors: list[str] = []
        if manifest.get("artifact") != "tcia_metadata_v2_bundle":
            errors.append("unexpected manifest artifact")
        schema_version = manifest.get("schema_version")
        if not isinstance(schema_version, int) or isinstance(schema_version, bool) or schema_version not in {2, 3}:
            errors.append("unsupported manifest schema_version")
        fingerprint = manifest.get("release_fingerprint")
        if not isinstance(fingerprint, str) or not fingerprint.strip():
            errors.append("manifest release_fingerprint is missing")
        if receipt.get("artifact") != "tcia_metadata_v2_install":
            errors.append("unexpected install receipt artifact")
        if receipt.get("release_fingerprint") != fingerprint:
            errors.append("manifest and install receipt release_fingerprint differ")
        profiles = manifest.get("profiles")
        components = manifest.get("components")
        assets = manifest.get("assets")
        if not isinstance(profiles, dict) or not profiles:
            errors.append("manifest profiles are missing")
            profiles = {}
        if not isinstance(components, dict) or not components:
            errors.append("manifest components are missing")
            components = {}
        if not isinstance(assets, dict) or not assets:
            errors.append("manifest assets are missing")
            assets = {}
        profile = receipt.get("installed_profile")
        installed_assets = receipt.get("installed_assets")
        if not isinstance(profile, str) or profile not in profiles:
            errors.append("receipt installed_profile is not declared by the manifest")
            expected_assets: list[str] = []
        else:
            expected_assets = (profiles.get(profile) or {}).get("assets") or []
            if not isinstance(expected_assets, list) or not all(isinstance(item, str) for item in expected_assets):
                errors.append("installed profile assets are malformed")
                expected_assets = []
        if not isinstance(installed_assets, list) or not all(isinstance(item, str) for item in installed_assets):
            errors.append("receipt installed_assets are malformed")
            installed_assets = []
        elif installed_assets != expected_assets:
            errors.append("receipt installed_assets do not match the installed profile")
        for name in installed_assets:
            details = assets.get(name)
            if not isinstance(details, dict) or not details.get("sha256") or not isinstance(details.get("bytes"), int):
                errors.append(f"installed asset metadata is incomplete: {name}")
        component_assets: set[str] = set()
        for name, details in components.items():
            if not isinstance(details, dict):
                errors.append(f"component metadata is malformed: {name}")
                continue
            database_asset = details.get("database_asset")
            if not isinstance(database_asset, str) or database_asset not in assets:
                errors.append(f"component database asset is undeclared: {name}")
                continue
            component_assets.add(database_asset)
            if database_asset in installed_assets:
                if not details.get("sqlite_sha256"):
                    errors.append(f"installed component has no sqlite_sha256: {name}")
                if not isinstance(details.get("schema_version"), (str, int)):
                    errors.append(f"installed component has no schema_version: {name}")
        for required in ("tcia_snapshot.sqlite.gz", "participant_inventory.sqlite.gz"):
            if required not in installed_assets:
                errors.append(f"required research_core asset is not installed: {required}")
            if required not in component_assets:
                errors.append(f"required research_core component is not declared: {required}")
        if errors:
            raise ServiceUnavailableError("Invalid V2 install contract: " + "; ".join(errors))
        return manifest, receipt

    def _component_identity(self, database_asset: str) -> str:
        manifest, receipt = self._installed_contract()
        if database_asset not in (receipt.get("installed_assets") or []):
            raise ServiceUnavailableError(f"Required V2 component is not installed: {database_asset}")
        component = next(
            (
                details for details in (manifest.get("components") or {}).values()
                if isinstance(details, dict) and details.get("database_asset") == database_asset
            ),
            None,
        )
        if component is None:
            raise ServiceUnavailableError(f"Required V2 component is not declared: {database_asset}")
        component_path = self._component_paths().get(database_asset)
        if component_path is None or not component_path.is_file():
            raise ServiceUnavailableError(f"Required V2 component is unavailable: {database_asset}")
        generation = self._file_generation(component_path)
        return ":".join(
            (
                str(manifest["release_fingerprint"]),
                database_asset,
                str(component.get("sqlite_sha256") or ""),
                *(str(value) for value in generation),
            )
        )

    def _component_paths(self) -> dict[str, Path]:
        return {
            "tcia_snapshot.sqlite.gz": self.snapshot_db,
            "participant_inventory.sqlite.gz": self.participant_db,
            "controlled_access_metadata.sqlite.gz": self.controlled_db,
            "clinical_metadata.sqlite.gz": self.clinical_db,
            "public_non_dicom_metadata.sqlite.gz": self.public_non_dicom_db,
        }

    @staticmethod
    def _file_generation(path: Path) -> tuple[int, int, int, int, int]:
        stat = path.stat()
        return (
            stat.st_dev,
            stat.st_ino,
            stat.st_size,
            stat.st_mtime_ns,
            stat.st_ctime_ns,
        )

    def _cursor_filters(self, filters: dict[str, Any], database_asset: str) -> dict[str, Any]:
        return {
            **pagination_filters(filters),
            "_component_identity": self._component_identity(database_asset),
        }

    def _visible_dataset_keys(self) -> set[tuple[str, str]]:
        with self._connect_snapshot() as conn:
            return {
                (str(row[0]).strip().casefold(), str(row[1]).strip().casefold())
                for row in conn.execute(
                    "SELECT DISTINCT dataset_type, short_title "
                    "FROM agent_dataset_access_summary WHERE hidden = 0"
                )
                if row[0] and row[1]
            }

    @staticmethod
    def _visible_pair_sql(
        keys: set[tuple[str, str]], *, alias: str = ""
    ) -> tuple[str, list[str]]:
        prefix = f"{alias}." if alias else ""
        if not keys:
            return "0 = 1", []
        grouped: dict[str, list[str]] = {}
        for dataset_type, short_title in sorted(keys):
            grouped.setdefault(dataset_type, []).append(short_title)
        clauses: list[str] = []
        params: list[str] = []
        for dataset_type, titles in grouped.items():
            clauses.append(
                f"(lower({prefix}dataset_type) = ? AND lower({prefix}short_title) "
                f"IN ({','.join('?' for _ in titles)}))"
            )
            params.extend([dataset_type, *titles])
        return "(" + " OR ".join(clauses) + ")", params

    def _visible_types_for_title(self, short_title: str) -> list[str]:
        title = short_title.strip().casefold()
        return sorted(dataset_type for dataset_type, candidate in self._visible_dataset_keys() if candidate == title)

    def _require_visible_dataset(
        self, short_title: str, dataset_type: str | None = None
    ) -> list[str]:
        types = self._visible_types_for_title(short_title)
        if dataset_type:
            requested = dataset_type.strip().casefold()
            if requested not in types:
                raise NotFoundError(
                    f"No visible TCIA dataset found for dataset_type={dataset_type!r}, short_title={short_title!r}"
                )
            return [requested]
        if not types:
            raise NotFoundError(f"No visible TCIA dataset found for short_title={short_title!r}")
        return types

    def bundle_info(self) -> dict[str, Any]:
        """Return the installed V2 contract without scanning SQLite payloads."""
        info: dict[str, Any] = {
            "v2_bundle_manifest_exists": self.bundle_manifest.exists(),
            "v2_install_state_exists": self.v2_install_state.exists(),
            "count_policy": "Build-time metadata only; request-time SQLite recounts are intentionally omitted.",
        }
        bundle: dict[str, Any] = {}
        if self.bundle_manifest.exists():
            try:
                bundle = json.loads(self.bundle_manifest.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                info["v2_bundle_error"] = str(exc)
            else:
                info["v2_bundle"] = {
                    "artifact": bundle.get("artifact"),
                    "schema_version": bundle.get("schema_version"),
                    "release_channel": bundle.get("release_channel"),
                    "release_tag": bundle.get("release_tag"),
                    "release_contract": bundle.get("release_contract"),
                    "release_fingerprint": bundle.get("release_fingerprint"),
                    "generated_at_utc": bundle.get("generated_at_utc"),
                    "producer": bundle.get("producer"),
                    "components": bundle.get("components"),
                    "profiles": bundle.get("profiles"),
                }
        install: dict[str, Any] = {}
        if self.v2_install_state.exists():
            try:
                install = json.loads(self.v2_install_state.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                info["v2_install_state_error"] = str(exc)
            else:
                info["v2_install"] = install

        installed_assets = set(install.get("installed_assets") or [])
        if not installed_assets:
            installed_profile = str(install.get("installed_profile") or "")
            installed_assets.update(
                ((bundle.get("profiles") or {}).get(installed_profile) or {}).get("assets") or []
            )
        info["v2_capabilities"] = {
            "participant_search": "participant_inventory.sqlite.gz" in installed_assets,
            "participant_summary": "participant_inventory.sqlite.gz" in installed_assets and any(
                component.get("database_asset") == "participant_inventory.sqlite.gz"
                and isinstance(component.get("schema_version"), int)
                and component["schema_version"] >= 10
                for component in (bundle.get("components") or {}).values()
            ),
            "public_non_dicom_detail": "public_non_dicom_metadata.sqlite.gz" in installed_assets,
            "controlled_access_detail": "controlled_access_metadata.sqlite.gz" in installed_assets,
            "clinical_detail": "clinical_metadata.sqlite.gz" in installed_assets,
            "audit_support": {
                "public_non_dicom_audit.sqlite.gz",
                "participant_inventory_audit.sqlite.gz",
            }.issubset(installed_assets),
            "bundle_manifest": self.bundle_manifest.exists(),
            "install_state": self.v2_install_state.exists(),
            "public_dicom_authority": "IDC",
            "publication_authority": "TCIA WordPress snapshot; verified analytical use: TCIA EndNote library",
            "datacite_metadata": "tcia_snapshot.sqlite.gz" in installed_assets,
            "verified_analytical_publications": "tcia_snapshot.sqlite.gz" in installed_assets,
        }
        return info

    def readiness_info(self) -> dict[str, Any]:
        """Validate installed identity and query surfaces, cached until a file changes."""
        manifest, receipt = self._installed_contract()
        installed_assets = set(receipt["installed_assets"])
        component_paths = self._component_paths()
        active_paths = [self.bundle_manifest, self.v2_install_state]
        missing: list[str] = []
        for asset, path in component_paths.items():
            if asset in installed_assets:
                active_paths.append(path)
                if not path.is_file():
                    missing.append(asset)
                expected_path = self.bundle_manifest.parent / asset.removesuffix(".gz")
                if path.resolve() != expected_path.resolve():
                    missing.append(f"{asset}:configured path is outside the installed bundle")
        if missing:
            raise ServiceUnavailableError("Installed V2 artifacts are unavailable: " + ", ".join(missing))
        signature = tuple(
            (str(path), *self._file_generation(path)) for path in active_paths
        )
        if self._readiness_cache and self._readiness_cache[0] == signature:
            cached = self._readiness_cache[1]
            if isinstance(cached, str):
                raise ServiceUnavailableError(cached)
            return dict(cached)

        required_objects = REQUIRED_PUBLIC_QUERY_OBJECTS
        try:
            with self._connect_snapshot() as conn:
                for name in required_objects["tcia_snapshot.sqlite.gz"]:
                    if not self._object_exists(conn, name):
                        missing.append(f"snapshot:{name}")
                snapshot_component = next(
                    details for details in manifest["components"].values()
                    if details.get("database_asset") == "tcia_snapshot.sqlite.gz"
                )
                snapshot_schema = self._read_meta_table(conn, "snapshot_meta").get("schema_version")
                if snapshot_schema is None:
                    missing.append("tcia_snapshot.sqlite.gz:schema_version metadata")
                elif str(snapshot_schema) != str(snapshot_component.get("schema_version")):
                    missing.append(
                        "tcia_snapshot.sqlite.gz:schema_version "
                        f"{snapshot_schema!r} does not match manifest "
                        f"{snapshot_component.get('schema_version')!r}"
                    )
            connectors = {
                "participant_inventory.sqlite.gz": self._connect_participants,
                "controlled_access_metadata.sqlite.gz": self._connect_controlled,
                "clinical_metadata.sqlite.gz": self._connect_clinical,
                "public_non_dicom_metadata.sqlite.gz": self._connect_public_non_dicom,
            }
            meta_tables = {
                "participant_inventory.sqlite.gz": "participant_inventory_meta",
                "controlled_access_metadata.sqlite.gz": "controlled_meta",
                "clinical_metadata.sqlite.gz": "clinical_meta",
                "public_non_dicom_metadata.sqlite.gz": "artifact_meta",
            }
            for asset, connector in connectors.items():
                if asset not in installed_assets:
                    continue
                with connector() as conn:
                    for name in required_objects[asset]:
                        if not self._object_exists(conn, name):
                            missing.append(f"{asset}:{name}")
                    component = next(
                        details for details in manifest["components"].values()
                        if details.get("database_asset") == asset
                    )
                    if asset == "participant_inventory.sqlite.gz" and int(component.get("schema_version") or 0) >= 10:
                        for name in ("participant_groups", "participant_group_members", "agent_participant_summary",
                                     "agent_participant_group_members", "participant_issue_dispositions"):
                            if not self._object_exists(conn, name):
                                missing.append(f"{asset}:{name}")
                    metadata = self._read_meta_table(conn, meta_tables[asset])
                    actual_schema = metadata.get("schema_version")
                    if actual_schema is None:
                        missing.append(f"{asset}:schema_version metadata")
                    elif str(actual_schema) != str(component.get("schema_version")):
                        missing.append(
                            f"{asset}:schema_version {actual_schema!r} does not match "
                            f"manifest {component.get('schema_version')!r}"
                        )
        except sqlite3.Error as exc:
            raise ServiceUnavailableError(f"A required SQLite artifact is not queryable: {exc}") from None
        if missing:
            message = "Required V2 query surfaces are unavailable: " + ", ".join(missing)
            self._readiness_cache = (signature, message)
            raise ServiceUnavailableError(message)

        visible = self._visible_dataset_keys()
        mismatches: list[str] = []

        def check_pairs(asset: str, connector: Any, tables: tuple[str, ...]) -> None:
            if asset not in installed_assets:
                return
            with connector() as conn:
                for table in tables:
                    rows = conn.execute(
                        f"SELECT DISTINCT dataset_type, short_title FROM {table}"
                    )
                    for dataset_type, short_title in rows:
                        key = (str(dataset_type or "").strip().casefold(), str(short_title or "").strip().casefold())
                        if key not in visible and len(mismatches) < 10:
                            mismatches.append(f"{asset}:{table}:{dataset_type}/{short_title}")

        check_pairs(
            "participant_inventory.sqlite.gz", self._connect_participants,
            ("participants",),
        )
        check_pairs(
            "controlled_access_metadata.sqlite.gz", self._connect_controlled,
            ("agent_controlled_dataset_summary",),
        )
        check_pairs(
            "public_non_dicom_metadata.sqlite.gz", self._connect_public_non_dicom,
            ("agent_public_non_dicom_assets",),
        )
        if "clinical_metadata.sqlite.gz" in installed_assets:
            visible_title_types: dict[str, set[str]] = {}
            for dataset_type, title in visible:
                visible_title_types.setdefault(title, set()).add(dataset_type)
            with self._connect_clinical() as conn:
                for table in ("agent_clinical_dataset_summary",):
                    for (short_title,) in conn.execute(
                        f"SELECT DISTINCT short_title FROM {table}"
                    ):
                        title = str(short_title or "").strip().casefold()
                        if len(visible_title_types.get(title, set())) != 1 and len(mismatches) < 10:
                            mismatches.append(f"clinical_metadata.sqlite.gz:{table}:{short_title}")
        if mismatches:
            message = (
                "Installed V2 components contain datasets absent from the visible WordPress snapshot: "
                + ", ".join(mismatches)
            )
            self._readiness_cache = (signature, message)
            raise ServiceUnavailableError(message)

        result = {
            "status": "ready",
            "release_fingerprint": manifest["release_fingerprint"],
            "release_tag": manifest.get("release_tag"),
            "installed_profile": receipt["installed_profile"],
            "capabilities": self.bundle_info().get("v2_capabilities", {}),
        }
        self._readiness_cache = (signature, dict(result))
        return result

    def snapshot_info(self) -> dict[str, Any]:
        info: dict[str, Any] = {
            "snapshot_exists": self.snapshot_db.exists(),
            "controlled_access_db_exists": self.controlled_db.exists(),
            "nifti_metadata_db_exists": self.nifti_db.exists(),
            "pathology_metadata_db_exists": self.pathology_db.exists(),
            "clinical_metadata_db_exists": self.clinical_db.exists(),
            "participant_inventory_db_exists": self.participant_db.exists(),
            "public_non_dicom_metadata_db_exists": self.public_non_dicom_db.exists(),
            "v2_bundle_manifest_exists": self.bundle_manifest.exists(),
            "v2_install_state_exists": self.v2_install_state.exists(),
            "controlled_access_policy_url": CONTROLLED_ACCESS_POLICY_URL,
        }
        if self.bundle_manifest.exists():
            try:
                bundle = json.loads(self.bundle_manifest.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                info["v2_bundle_error"] = str(exc)
            else:
                info["v2_bundle"] = {
                    "artifact": bundle.get("artifact"),
                    "schema_version": bundle.get("schema_version"),
                    "release_channel": bundle.get("release_channel"),
                    "release_tag": bundle.get("release_tag"),
                    "release_fingerprint": bundle.get("release_fingerprint"),
                    "producer": bundle.get("producer"),
                    "components": bundle.get("components"),
                }
        if self.v2_install_state.exists():
            try:
                state = json.loads(self.v2_install_state.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                info["v2_install_state_error"] = str(exc)
            else:
                info["v2_install"] = state
        if self.snapshot_db.exists():
            with self._connect_snapshot() as conn:
                meta = {}
                for row in conn.execute("SELECT key, value FROM snapshot_meta"):
                    try:
                        meta[row["key"]] = json.loads(row["value"])
                    except json.JSONDecodeError:
                        meta[row["key"]] = row["value"]
                info["snapshot_meta"] = meta
                info["counts"] = {
                    "visible_datasets": conn.execute(
                        "SELECT COUNT(*) FROM agent_datasets WHERE hidden = 0"
                    ).fetchone()[0],
                    "visible_current_downloads": conn.execute(
                        "SELECT COUNT(*) FROM agent_current_downloads WHERE hidden = 0"
                    ).fetchone()[0],
                    "visible_mixed_datasets": conn.execute(
                        """
                        SELECT COUNT(*)
                        FROM agent_dataset_access_summary
                        WHERE hidden = 0 AND resolved_access_level = 'mixed'
                        """
                    ).fetchone()[0],
                    "visible_controlled_or_mixed_datasets": conn.execute(
                        """
                        SELECT COUNT(*)
                        FROM agent_dataset_access_summary
                        WHERE hidden = 0
                          AND resolved_access_level IN ('controlled', 'mixed')
                        """
                    ).fetchone()[0],
                }
                info["counts"]["dataset_version_rows"] = self._count_object(
                    conn, "agent_dataset_versions"
                )
                info["counts"]["dataset_v1_release_rows"] = self._count_object(
                    conn, "agent_dataset_v1_releases"
                )
                info["capabilities"] = {
                    "release_history": self._object_exists(conn, "agent_dataset_versions")
                    and self._object_exists(conn, "agent_dataset_v1_releases"),
                    "external_resource_labels": "external_resource_labels"
                    in self._columns(conn, "agent_dataset_access_summary"),
                }
        if self.controlled_db.exists():
            with self._connect_controlled() as conn:
                info["controlled_access_counts"] = {
                    "datasets": conn.execute(
                        "SELECT COUNT(*) FROM agent_controlled_dataset_summary"
                    ).fetchone()[0],
                    "file_rows": conn.execute(
                        "SELECT COUNT(*) FROM agent_controlled_files"
                    ).fetchone()[0],
                }
        if self.nifti_db.exists():
            with self._connect_nifti() as conn:
                info["nifti_metadata"] = self._read_meta_table(conn, "harvest_meta")
                info["nifti_counts"] = {
                    "datasets": self._count_object(conn, "agent_nifti_dataset_summary")
                    if self._object_exists(conn, "agent_nifti_dataset_summary")
                    else conn.execute("SELECT COUNT(DISTINCT short_title) FROM nifti_downloads").fetchone()[0],
                    "downloads": self._count_object(conn, "nifti_downloads"),
                    "radiology_series_rows": self._count_object(conn, "radiology_series"),
                    "derived_objects": self._count_object(conn, "derived_objects"),
                    "non_dicom_files": self._count_object(conn, "non_dicom_files"),
                    "package_files": self._count_object(conn, "package_files"),
                    "aspera_root_sums_inventory": self._count_object(conn, "aspera_root_sums_inventory"),
                    "has_agent_views": self._object_exists(conn, "agent_nifti_dataset_summary"),
                }
        if self.pathology_db.exists():
            with self._connect_pathology() as conn:
                info["pathology_metadata"] = self._read_meta_table(conn, "pathology_meta")
                info["pathology_counts"] = {
                    "datasets": self._count_object(conn, "agent_pathology_dataset_summary")
                    if self._object_exists(conn, "agent_pathology_dataset_summary")
                    else conn.execute("SELECT COUNT(DISTINCT short_title) FROM pathology_downloads").fetchone()[0],
                    "downloads": self._count_object(conn, "pathology_downloads"),
                    "package_files": self._count_object(conn, "pathology_package_files"),
                    "file_objects": self._count_object(conn, "pathology_file_objects"),
                    "pathdb_slide_crosswalk": self._count_object(conn, "pathdb_slide_crosswalk"),
                    "disparities": self._count_object(conn, "pathology_disparities"),
                    "has_agent_views": self._object_exists(conn, "agent_pathology_dataset_summary"),
                }
        if self.clinical_db.exists():
            with self._connect_clinical() as conn:
                info["clinical_metadata"] = self._read_meta_table(conn, "clinical_meta")
                info["clinical_counts"] = {
                    "datasets": self._count_object(conn, "agent_clinical_dataset_summary"),
                    "image_linked_subjects": self._count_object(conn, "agent_clinical_subjects"),
                    "all_source_subjects": self._count_object(conn, "agent_clinical_all_subjects"),
                    "facts": self._count_object(conn, "agent_clinical_facts"),
                    "conflicts": self._count_object(conn, "agent_clinical_conflicts"),
                    "has_agent_views": all(
                        self._object_exists(conn, name)
                        for name in (
                            "agent_clinical_dataset_summary",
                            "agent_clinical_subjects",
                            "agent_clinical_all_subjects",
                            "agent_clinical_facts",
                            "agent_clinical_conflicts",
                        )
                    ),
                }
        if self.participant_db.exists():
            with self._connect_participants() as conn:
                info["participant_inventory"] = self._read_meta_table(
                    conn, "participant_inventory_meta"
                )
                info["participant_counts"] = {
                    "participants": self._count_object(conn, "agent_participant_search"),
                    "assets": self._count_object(conn, "agent_participant_assets"),
                    "identifiers": self._count_object(conn, "agent_participant_identifiers"),
                    "unlinked_dataset_assets": self._count_object(
                        conn, "agent_dataset_assets_without_participant_crosswalk"
                    ),
                    "link_issues": self._count_object(conn, "agent_participant_link_issues"),
                }
        if self.public_non_dicom_db.exists():
            with self._connect_public_non_dicom() as conn:
                info["public_non_dicom_metadata"] = self._read_meta_table(conn, "artifact_meta")
                info["public_non_dicom_counts"] = {
                    "datasets": self._count_object(conn, "agent_public_non_dicom_dataset_summary"),
                    "assets": self._count_object(conn, "agent_public_non_dicom_assets"),
                    "participant_links": self._count_object(
                        conn, "agent_public_non_dicom_asset_participants"
                    ),
                    "review_issues": self._count_object(
                        conn, "agent_public_non_dicom_review_issues"
                    ),
                }
        info["v2_capabilities"] = {
            "participant_search": self.participant_db.exists(),
            "public_non_dicom_detail": self.public_non_dicom_db.exists(),
            "bundle_manifest": self.bundle_manifest.exists(),
            "install_state": self.v2_install_state.exists(),
            "public_dicom_authority": "IDC",
            "publication_authority": "TCIA WordPress snapshot; verified analytical use: TCIA EndNote library",
            "datacite_metadata": self.snapshot_db.exists(),
            "verified_analytical_publications": self.snapshot_db.exists(),
        }
        return info

    def search_datasets(self, **filters: Any) -> dict[str, Any]:
        limit = coerce_limit(filters.get("limit"))
        dataset_type = normalize_dataset_type(filters.get("dataset_type", "both"), allow_both=True)
        cursor_filters = self._cursor_filters(
            {**filters, "dataset_type": dataset_type, "_exact_labels": True},
            "tcia_snapshot.sqlite.gz",
        )
        offset = decode_cursor(filters.get("cursor"), cursor_filters)
        query = str(filters.get("query") or "").strip()
        short_titles = [item.lower() for item in as_list(filters.get("short_titles"))]
        access_levels = [item.lower() for item in as_list(filters.get("access_levels"))]
        modalities = as_list(filters.get("modalities"))
        data_types = as_list(filters.get("data_types"))
        download_types = as_list(filters.get("download_types"))
        file_types = as_list(filters.get("file_types"))
        cancer_types = as_list(filters.get("cancer_types"))
        cancer_locations = as_list(filters.get("cancer_locations"))
        species = as_list(filters.get("species"))
        programs = as_list(filters.get("programs"))
        external_resources = as_list(filters.get("external_resources"))
        has_external_clinical_resource = filters.get("has_external_clinical_resource")
        doi = str(filters.get("doi") or "").strip().lower()

        sql = "SELECT * FROM agent_dataset_access_summary WHERE hidden = 0"
        params: list[Any] = []
        if dataset_type != "both":
            sql += " AND lower(dataset_type) = ?"
            params.append(dataset_type)
        if short_titles:
            sql += f" AND lower(short_title) IN ({','.join('?' for _ in short_titles)})"
            params.extend(short_titles)
        if access_levels:
            sql += (
                f" AND lower(COALESCE(resolved_access_level, access_level, '')) "
                f"IN ({','.join('?' for _ in access_levels)})"
            )
            params.extend(access_levels)
        if doi:
            sql += " AND lower(COALESCE(doi, '')) = ?"
            params.append(doi)
        if query:
            like = f"%{query.lower()}%"
            sql += (
                " AND (lower(COALESCE(short_title, '')) LIKE ?"
                " OR lower(COALESCE(title, '')) LIKE ?"
                " OR lower(COALESCE(summary, '')) LIKE ?"
                " OR lower(COALESCE(abstract, '')) LIKE ?"
                " OR lower(COALESCE(detailed_description, '')) LIKE ?"
                " OR lower(COALESCE(doi, '')) LIKE ?)"
            )
            params.extend([like] * 6)

        with self._connect_snapshot() as conn:
            columns = self._columns(conn, "agent_dataset_access_summary")
            for column, requested in (
                ("download_data_types", modalities + data_types),
                ("download_types", download_types),
                ("download_file_types", file_types),
                ("cancer_types", cancer_types),
                ("cancer_locations", cancer_locations),
                ("species", species),
                ("program", programs),
                ("external_resources", external_resources),
            ):
                if column not in columns:
                    continue
                for value in requested:
                    sql += f" AND tcia_has_label({column}, ?)"
                    params.append(value)
            if has_external_clinical_resource is not None:
                if "has_external_clinical_resource" not in columns:
                    raise TciaServiceError(
                        "This snapshot does not expose has_external_clinical_resource. "
                        "Refresh with `python scripts/tcia_v2_bundle.py install --profile research_core`."
                    )
                sql += " AND COALESCE(has_external_clinical_resource, 0) = ?"
                params.append(1 if is_truthy(has_external_clinical_resource) else 0)

            sql += " ORDER BY lower(short_title), source, id LIMIT ? OFFSET ?"
            params.extend([limit + 1, offset])
            rows = [compact_dataset(row) for row in conn.execute(sql, params).fetchall()]
        result = page_envelope(
            "datasets", rows, limit=limit, offset=offset, cursor_filters=cursor_filters
        )
        result["note"] = "Only visible TCIA WordPress records are returned."
        return result

    def _compact_download(self, row):
        download = compact_download(row)
        if (
            download["download_method"] == "dicom_manifest"
            and download["access_level"] in OPEN_LEVELS
            and is_public_manifest(download["download_url"] or "")
        ):
            providers = []
            if self.participant_db.is_file():
                with self._connect_participants() as conn:
                    if self._object_exists(conn, "public_dicom_manifest_series"):
                        providers = conn.execute(
                            "SELECT DISTINCT provider FROM public_dicom_manifest_series "
                            "WHERE manifest_url = ? AND dataset_type = ? AND short_title = ?",
                            (download["download_url"], download["dataset_type"], download["short_title"]),
                        ).fetchall()
            provider_names = {r[0] for r in providers}
            if "NBIA" in provider_names:
                download["search_url"] = None
            if provider_names == {"NBIA"}:
                download["route_system"] = "NBIA"
        return download

    def get_dataset(self, short_title: str) -> dict[str, Any]:
        title = short_title.strip().lower()
        if not title:
            raise InvalidRequestError("short_title is required")
        with self._connect_snapshot() as conn:
            rows = conn.execute(
                f"""
                SELECT *
                FROM agent_dataset_access_summary
                WHERE lower(short_title) = ? AND hidden = 0
                ORDER BY source
                """,
                (title,),
            ).fetchall()
            if not rows:
                raise NotFoundError(f"No visible TCIA dataset found for short_title={short_title!r}")
            downloads = conn.execute(
                """
                SELECT d.*
                FROM agent_current_downloads AS d
                WHERE lower(d.short_title) = ? AND d.hidden = 0
                  AND EXISTS (
                    SELECT 1 FROM agent_dataset_access_summary AS s
                    WHERE s.hidden = 0
                      AND s.source = d.parent_source AND s.id = d.parent_id
                      AND lower(s.dataset_type) = lower(d.dataset_type)
                      AND lower(s.short_title) = lower(d.short_title)
                  )
                ORDER BY download_id, download_title
                """,
                (title,),
            ).fetchall()
            related = conn.execute(
                """
                SELECT *
                FROM agent_dataset_access_summary
                WHERE hidden = 0
                  AND source = 'analysis-results'
                  AND tcia_source_collection(source_collections, ?)
                ORDER BY lower(short_title)
                LIMIT 25
                """,
                (title,),
            ).fetchall()
        return {
            "datasets": [full_dataset(row) for row in rows],
            "current_downloads": [self._compact_download(row) for row in downloads],
            "related_analysis_results": [compact_dataset(row) for row in related],
            "caveats": [
                "TCIA publication status is based on visible WordPress Collection and Analysis Result records.",
                "Use download-level labels for modality, file type, and access routing decisions.",
            ],
        }

    def search_datacite_dois(self, **filters: Any) -> dict[str, Any]:
        limit = coerce_limit(filters.get("limit"))
        cursor_filters = self._cursor_filters(filters, "tcia_snapshot.sqlite.gz")
        offset = decode_cursor(filters.get("cursor"), cursor_filters)
        query = str(filters.get("query") or "").strip().lower()
        dois = [value.strip().lower() for value in as_list(filters.get("dois")) if value.strip()]
        short_titles = [value.strip().lower() for value in as_list(filters.get("short_titles")) if value.strip()]
        sort_by = str(filters.get("sort_by") or "doi").strip().lower()
        sort_columns = {
            "doi": "lower(doi)",
            "citation_count": "citation_count DESC, lower(doi)",
            "view_count": "view_count DESC, lower(doi)",
            "download_count": "download_count DESC, lower(doi)",
            "publication_year": "publication_year DESC, lower(doi)",
        }
        if sort_by not in sort_columns:
            raise InvalidRequestError(
                "sort_by must be one of: doi, citation_count, view_count, download_count, publication_year"
            )
        sql = "SELECT * FROM agent_datacite_dois WHERE 1 = 1"
        params: list[Any] = []
        if dois:
            sql += f" AND lower(doi) IN ({','.join('?' for _ in dois)})"
            params.extend(dois)
        if short_titles:
            sql += f" AND lower(tcia_short_name) IN ({','.join('?' for _ in short_titles)})"
            params.extend(short_titles)
        if query:
            like = f"%{query}%"
            sql += (
                " AND (lower(COALESCE(doi, '')) LIKE ? OR lower(COALESCE(tcia_short_name, '')) LIKE ?"
                " OR lower(COALESCE(title, '')) LIKE ? OR lower(COALESCE(publisher, '')) LIKE ?"
                " OR lower(COALESCE(creators, '')) LIKE ?)"
            )
            params.extend([like] * 5)
        sql += f" ORDER BY {sort_columns[sort_by]} LIMIT ? OFFSET ?"
        params.extend([limit + 1, offset])
        with self._connect_snapshot() as conn:
            rows = [compact_datacite(row) for row in conn.execute(sql, params).fetchall()]
        result = page_envelope(
            "dois", rows, limit=limit, offset=offset, cursor_filters=cursor_filters
        )
        result["metrics_note"] = (
            "citation_count, view_count, download_count, and reference_count are DataCite event "
            "metrics observed in the release snapshot; they are not TCIA download totals."
        )
        return result

    def get_datacite_doi(self, doi: str, citation_style: str = "apa") -> dict[str, Any]:
        requested = doi.strip().lower()
        if not requested:
            raise InvalidRequestError("doi is required")
        with self._connect_snapshot() as conn:
            row = conn.execute(
                "SELECT * FROM agent_datacite_dois WHERE lower(doi) = ?", (requested,)
            ).fetchone()
        if not row:
            raise NotFoundError(f"No TCIA DataCite record found for DOI {doi!r}")
        record = compact_datacite(row)
        metadata = parse_json_object(row["normalized_json"])
        normalized_style = citation_style.strip().lower().replace("_", "-")
        if normalized_style == "chicago":
            normalized_style = "chicago-author-date"
        if normalized_style == "bib":
            normalized_style = "bibtex"
        record.update(
            {
                "citation_style": normalized_style,
                "formatted_citation": format_datacite_citation(metadata, normalized_style),
                "metadata": metadata,
            }
        )
        return {
            "record": record,
            "provenance_note": (
                "Metadata and event metrics come from DataCite in the installed immutable TCIA snapshot. "
                "Confirm TCIA publication and access details through the matching WordPress dataset record."
            ),
        }

    def search_verified_publications(self, **filters: Any) -> dict[str, Any]:
        limit = coerce_limit(filters.get("limit"))
        cursor_filters = self._cursor_filters(filters, "tcia_snapshot.sqlite.gz")
        offset = decode_cursor(filters.get("cursor"), cursor_filters)
        query = str(filters.get("query") or "").strip().lower()
        dataset_dois = [value.strip().lower() for value in as_list(filters.get("dataset_dois")) if value.strip()]
        short_titles = [value.strip().lower() for value in as_list(filters.get("short_titles")) if value.strip()]
        from_year = filters.get("from_year")
        to_year = filters.get("to_year")
        sql = "SELECT DISTINCT p.* FROM agent_tcia_publications p"
        params: list[Any] = []
        if dataset_dois or short_titles:
            sql += " JOIN tcia_publication_dataset_dois pd ON pd.rec_number = p.rec_number"
        if short_titles:
            sql += " JOIN agent_datasets d ON lower(d.doi) = lower(pd.dataset_doi)"
        sql += " WHERE 1 = 1"
        if dataset_dois:
            sql += f" AND lower(pd.dataset_doi) IN ({','.join('?' for _ in dataset_dois)})"
            params.extend(dataset_dois)
        if short_titles:
            sql += f" AND lower(d.short_title) IN ({','.join('?' for _ in short_titles)})"
            params.extend(short_titles)
        if query:
            like = f"%{query}%"
            sql += (
                " AND (lower(COALESCE(p.title, '')) LIKE ? OR lower(COALESCE(p.authors, '')) LIKE ?"
                " OR lower(COALESCE(p.journal, '')) LIKE ? OR lower(COALESCE(p.doi, '')) LIKE ?"
                " OR lower(COALESCE(p.abstract, '')) LIKE ? OR lower(COALESCE(p.keywords, '')) LIKE ?)"
            )
            params.extend([like] * 6)
        if from_year is not None:
            try:
                from_year_int = int(from_year)
            except (TypeError, ValueError):
                raise InvalidRequestError("from_year must be an integer") from None
            sql += " AND CAST(p.year AS INTEGER) >= ?"
            params.append(from_year_int)
        if to_year is not None:
            try:
                to_year_int = int(to_year)
            except (TypeError, ValueError):
                raise InvalidRequestError("to_year must be an integer") from None
            sql += " AND CAST(p.year AS INTEGER) <= ?"
            params.append(to_year_int)
        sql += " ORDER BY CAST(p.year AS INTEGER) DESC, lower(p.title), p.rec_number LIMIT ? OFFSET ?"
        params.extend([limit + 1, offset])
        with self._connect_snapshot() as conn:
            rows = [compact_publication(row) for row in conn.execute(sql, params).fetchall()]
        result = page_envelope(
            "publications", rows, limit=limit, offset=offset, cursor_filters=cursor_filters
        )
        result["verification_note"] = (
            "The TCIA-maintained EndNote library is treated as verified analytical use: the linked "
            "TCIA dataset was analyzed in the listed publication."
        )
        return result

    def get_dataset_impact(self, short_title: str, publication_limit: int = 25) -> dict[str, Any]:
        title = short_title.strip().lower()
        if not title:
            raise InvalidRequestError("short_title is required")
        limit = coerce_limit(publication_limit)
        with self._connect_snapshot() as conn:
            impact_rows = conn.execute(
                "SELECT * FROM agent_dataset_impact WHERE lower(short_title) = ? ORDER BY dataset_type",
                (title,),
            ).fetchall()
            if not impact_rows:
                raise NotFoundError(f"No visible TCIA dataset found for short_title={short_title!r}")
            publications = conn.execute(
                """
                SELECT DISTINCT p.*
                FROM agent_tcia_publications p
                JOIN tcia_publication_dataset_dois pd ON pd.rec_number = p.rec_number
                JOIN agent_datasets d ON lower(d.doi) = lower(pd.dataset_doi)
                WHERE lower(d.short_title) = ?
                ORDER BY CAST(p.year AS INTEGER) DESC, lower(p.title), p.rec_number
                LIMIT ?
                """,
                (title, limit),
            ).fetchall()
        impacts = []
        for row in impact_rows:
            data = dict(row)
            for key in (
                "datacite_citation_count",
                "datacite_view_count",
                "datacite_download_count",
                "datacite_reference_count",
                "verified_analytical_publication_count",
            ):
                data[key] = int(data.get(key) or 0)
            impacts.append(data)
        return {
            "impacts": impacts,
            "verified_publications": [compact_publication(row) for row in publications],
            "publication_limit": limit,
            "notes": [
                "Verified analytical publication counts come from TCIA's maintained EndNote library.",
                "DataCite event metrics are source-specific indicators and are not TCIA download totals.",
            ],
        }

    def get_dataset_versions(
        self,
        short_title: str,
        limit: int = 100,
    ) -> dict[str, Any]:
        title = short_title.strip().lower()
        if not title:
            raise InvalidRequestError("short_title is required")
        row_limit = coerce_limit(limit, default=100, maximum=500)
        with self._connect_snapshot() as conn:
            if not self._object_exists(conn, "agent_dataset_versions"):
                return {
                    "short_title": short_title,
                    "available": False,
                    "versions": [],
                    "count": 0,
                    "note": (
                        "The loaded snapshot does not include agent_dataset_versions. "
                        "Refresh with `python scripts/tcia_v2_bundle.py install --profile research_core`."
                    ),
                }
            rows = conn.execute(
                f"""
                SELECT v.*
                FROM agent_dataset_versions AS v
                WHERE lower(v.short_title) = ? AND v.hidden = 0
                  AND EXISTS (
                    SELECT 1 FROM agent_dataset_access_summary AS s
                    WHERE s.hidden = 0
                      AND lower(s.dataset_type) = lower(v.dataset_type)
                      AND lower(s.short_title) = lower(v.short_title)
                  )
                ORDER BY
                  CASE WHEN trim(COALESCE(version_number, '')) = '' THEN 1 ELSE 0 END,
                  CAST(NULLIF(version_number, '') AS INTEGER),
                  version_date,
                  CAST(NULLIF(version_id, '') AS INTEGER)
                LIMIT ?
                """,
                (title, row_limit),
            ).fetchall()
        return {
            "short_title": short_title,
            "available": True,
            "versions": [compact_dataset_version(row) for row in rows],
            "count": len(rows),
            "limit": row_limit,
            "note": (
                "Version rows come from TCIA WordPress /api/v2/versions matched to current "
                "Collection or Analysis Result short titles."
            ),
        }

    def get_dataset_v1_releases(self, **filters: Any) -> dict[str, Any]:
        limit = coerce_limit(filters.get("limit"), default=50, maximum=500)
        dataset_type = normalize_dataset_type(filters.get("dataset_type", "both"), allow_both=True)
        cursor_filters = self._cursor_filters(
            {**filters, "dataset_type": dataset_type.replace(" ", "_")}, "tcia_snapshot.sqlite.gz"
        )
        offset = decode_cursor(filters.get("cursor"), cursor_filters)
        short_titles = [item.lower() for item in as_list(filters.get("short_titles"))]
        released_since = str(filters.get("released_since") or "").strip()
        released_before = str(filters.get("released_before") or "").strip()
        with self._connect_snapshot() as conn:
            if not self._object_exists(conn, "agent_dataset_v1_releases"):
                return {
                    "available": False,
                    "v1_releases": [],
                    "count": 0,
                    "limit": limit,
                    "has_more": False,
                    "truncated": False,
                    "next_cursor": None,
                    "note": (
                        "The loaded snapshot does not include agent_dataset_v1_releases. "
                        "Refresh with `python scripts/tcia_v2_bundle.py install --profile research_core`."
                    ),
                }
            sql = "SELECT r.* FROM agent_dataset_v1_releases AS r WHERE 1 = 1"
            params: list[Any] = []
            sql += (
                " AND r.hidden = 0 AND EXISTS ("
                "SELECT 1 FROM agent_dataset_access_summary AS s WHERE s.hidden = 0 "
                "AND lower(s.dataset_type) = lower(r.dataset_type) "
                "AND lower(s.short_title) = lower(r.short_title))"
            )
            if short_titles:
                sql += f" AND lower(short_title) IN ({','.join('?' for _ in short_titles)})"
                params.extend(short_titles)
            if dataset_type != "both":
                sql += " AND lower(r.dataset_type) = ?"
                params.append(dataset_type)
            if released_since:
                sql += " AND COALESCE(v1_release_date, '') >= ?"
                params.append(released_since)
            if released_before:
                sql += " AND COALESCE(v1_release_date, '') < ?"
                params.append(released_before)
            sql += (
                " ORDER BY v1_release_date DESC, lower(short_title), source, id "
                "LIMIT ? OFFSET ?"
            )
            params.extend([limit + 1, offset])
            rows = conn.execute(sql, params).fetchall()
        result = page_envelope(
            "v1_releases", [compact_v1_release(row) for row in rows],
            limit=limit, offset=offset, cursor_filters=cursor_filters,
        )
        result.update({
            "available": True,
            "note": (
                "v1_release_date prefers matched WordPress version-1 rows and falls back to "
                "date_updated only for current records still on version 1; results are newest-first."
            ),
        })
        return result

    def get_current_downloads(self, short_title: str, **filters: Any) -> dict[str, Any]:
        title = short_title.strip().lower()
        if not title:
            raise InvalidRequestError("short_title is required")
        limit = coerce_limit(filters.get("limit"))
        cursor_filters = {
            "short_title": title,
            **self._cursor_filters({**filters, "_exact_labels": True}, "tcia_snapshot.sqlite.gz"),
        }
        offset = decode_cursor(filters.get("cursor"), cursor_filters)
        access_levels = [item.lower() for item in as_list(filters.get("access_levels"))]
        modalities = as_list(filters.get("modalities"))
        data_types = as_list(filters.get("data_types"))
        download_types = as_list(filters.get("download_types"))
        file_types = as_list(filters.get("file_types"))
        requires_annotations = is_truthy(filters.get("requires_annotations"))

        sql = (
            "SELECT d.* FROM agent_current_downloads AS d "
            "WHERE lower(d.short_title) = ? AND d.hidden = 0 AND EXISTS ("
            "SELECT 1 FROM agent_dataset_access_summary AS s WHERE s.hidden = 0 "
            "AND lower(s.dataset_type) = lower(d.dataset_type) "
            "AND lower(s.short_title) = lower(d.short_title))"
        )
        params: list[Any] = [title]
        if access_levels:
            sql += f" AND lower(COALESCE(access_level, '')) IN ({','.join('?' for _ in access_levels)})"
            params.extend(access_levels)
        for column, requested in (
            ("data_types", modalities + data_types),
            ("download_types", download_types),
            ("file_types", file_types),
        ):
            for value in requested:
                sql += f" AND tcia_has_label(d.{column}, ?)"
                params.append(value)
        sql += " ORDER BY download_id, download_title, download_row_id"
        if not requires_annotations:
            sql += " LIMIT ? OFFSET ?"
            params.extend([limit + 1, offset])
        with self._connect_snapshot() as conn:
            rows = [self._compact_download(row) for row in conn.execute(sql, params).fetchall()]
        if requires_annotations:
            rows = [row for row in rows if self._download_has_annotation(row)]
            rows = rows[offset : offset + limit + 1]
        result = page_envelope(
            "downloads", rows, limit=limit, offset=offset, cursor_filters=cursor_filters
        )
        result["short_title"] = short_title
        return result

    def _single_dataset_downloads(
        self, short_title: str, dataset_type: str | None
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        kind = normalize_dataset_type(dataset_type) if dataset_type is not None else None
        detail = self.get_dataset(short_title)
        candidates = detail["datasets"]
        if kind is not None:
            candidates = [row for row in candidates if row["dataset_type"].casefold() == kind]
        if not candidates:
            raise NotFoundError(
                f"No visible TCIA dataset found for dataset_type={dataset_type!r}, short_title={short_title!r}"
            )
        if len(candidates) != 1:
            raise InvalidRequestError("Choose dataset_type to resolve this short title unambiguously")
        dataset = candidates[0]
        rows = [
            row for row in detail["current_downloads"]
            if row["dataset_type"].casefold() == dataset["dataset_type"].casefold()
        ]
        return dataset, rows

    def get_download_plan(
        self,
        short_title: str,
        *,
        dataset_type: str | None = None,
        download_ids: list[str] | None = None,
        access_levels: list[str] | None = None,
    ) -> dict[str, Any]:
        """Return the complete selected metadata plan; never probe/download payloads."""
        for name, values in (("download_ids", download_ids), ("access_levels", access_levels)):
            if values is not None and (
                not isinstance(values, list)
                or not values
                or any(not isinstance(v, str) or not v.strip() for v in values)
            ):
                raise InvalidRequestError(f"{name} must be a nonempty list of strings")
        if access_levels is not None and set(access_levels) - {
            "open",
            "public",
            "open_noncommercial",
            "controlled",
            "unknown",
            "review_needed",
        }:
            raise InvalidRequestError("Unrecognized access level")
        dataset, rows = self._single_dataset_downloads(short_title, dataset_type)
        inventory_count = len(rows)
        if download_ids is not None:
            if set(download_ids) - {r["download_id"] for r in rows}:
                raise InvalidRequestError(
                    "A requested download ID is not in the current dataset inventory"
                )
            rows = [r for r in rows if r["download_id"] in download_ids]
        if access_levels is not None:
            levels = set(access_levels)
            if levels & {"open", "public"}:
                levels |= {"open", "public", "open_noncommercial"}
            rows = [r for r in rows if r.get("access_level") in levels]
        return {
            "plan_version": CONTRACT_VERSION,
            "short_title": dataset["short_title"],
            "dataset_type": dataset["dataset_type"],
            "downloads": rows,
            "software": software_catalog({r["software_requirement"] for r in rows}),
            "scope": {
                "inventory_groups": inventory_count,
                "selected_groups": len(rows),
                "download_ids": download_ids,
                "access_levels": access_levels,
            },
            "notes": [
                "Software requirements describe the published download workflow. Supported TCIA Python manifest handling is an alternative where available.",
                "Metadata only: local software, imaging-index coverage, credentials and transfer success have not been checked.",
                "Controlled metadata does not grant payload access.",
            ],
        }

    def summarize_access(self, short_title: str, dataset_type: str | None = None) -> dict[str, Any]:
        dataset, downloads = self._single_dataset_downloads(short_title, dataset_type)
        groups: dict[str, list[dict[str, Any]]] = {}
        for row in downloads:
            groups.setdefault(str(row.get("access_level") or "unknown"), []).append(row)
        notes = [
            "Creative Commons licenses are open access; Creative Commons NonCommercial licenses are open with a noncommercial-use restriction.",
            "Controlled/restricted downloads require the TCIA controlled-access workflow and must not be downloaded directly by this server.",
        ]
        if dataset.get("resolved_access_level") in {"controlled", "mixed"}:
            notes.append(f"Controlled-access policy: {CONTROLLED_ACCESS_POLICY_URL}")
        return {
            "dataset": dataset,
            "download_groups": groups,
            "controlled_access_policy_url": CONTROLLED_ACCESS_POLICY_URL,
            "notes": notes,
        }

    def find_controlled_access_datasets(self, **filters: Any) -> dict[str, Any]:
        limit = coerce_limit(filters.get("limit"))
        modalities = as_list(filters.get("modalities"))
        file_types = as_list(filters.get("file_types"))
        requires_annotations = is_truthy(filters.get("requires_annotations"))
        include_mixed = True if filters.get("include_mixed") is None else is_truthy(filters.get("include_mixed"))
        access_levels = ["controlled", "mixed"] if include_mixed else ["controlled"]
        with self._connect_snapshot() as conn:
            summaries = conn.execute(
                f"""
                SELECT *
                FROM agent_dataset_access_summary
                WHERE hidden = 0
                  AND resolved_access_level IN ({','.join('?' for _ in access_levels)})
                ORDER BY lower(short_title)
                """,
                access_levels,
            ).fetchall()
            downloads = conn.execute(
                """
                SELECT d.*
                FROM agent_current_downloads AS d
                WHERE d.hidden = 0
                  AND d.access_level IN ('controlled', 'mixed')
                  AND EXISTS (
                    SELECT 1 FROM agent_dataset_access_summary AS s
                    WHERE s.hidden = 0
                      AND lower(s.dataset_type) = lower(d.dataset_type)
                      AND lower(s.short_title) = lower(d.short_title)
                  )
                ORDER BY lower(short_title), download_id, download_title
                """
            ).fetchall()

        by_dataset: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in downloads:
            compact = self._compact_download(row)
            key = (
                str(compact.get("dataset_type") or "").casefold(),
                str(compact.get("short_title") or "").casefold(),
            )
            by_dataset.setdefault(key, []).append(compact)

        matches: list[dict[str, Any]] = []
        for row in summaries:
            dataset = compact_dataset(row)
            key = (
                str(dataset.get("dataset_type") or "").casefold(),
                str(dataset.get("short_title") or "").casefold(),
            )
            evidence = by_dataset.get(key, [])
            labels: list[str] = []
            for download in evidence:
                labels.extend(json_text_values(download, ["download_types", "data_types", "file_types"]))
                labels.append(str(download.get("download_title") or ""))
            if modalities and not all(self._label_matches(labels, modality) for modality in modalities):
                continue
            if file_types and not all(self._label_matches(labels, file_type) for file_type in file_types):
                continue
            if requires_annotations and not any(
                self._download_has_annotation(download) for download in evidence
            ):
                continue
            matches.append({"dataset": dataset, "matching_downloads": evidence})
            if len(matches) >= limit:
                break
        return {
            "datasets": matches,
            "count": len(matches),
            "limit": limit,
            "controlled_access_policy_url": CONTROLLED_ACCESS_POLICY_URL,
            "note": "Controlled metadata does not grant access; use TCIA policy and authorized Data Retriever workflows.",
        }

    def get_controlled_access_files(self, short_title: str, **filters: Any) -> dict[str, Any]:
        title = short_title.strip().lower()
        if not title:
            raise TciaServiceError("short_title is required")
        visible_types = self._require_visible_dataset(short_title)
        limit = coerce_limit(filters.get("limit"), default=50, maximum=500)
        route_systems = [item.lower() for item in as_list(filters.get("route_systems"))]
        modalities = [item.upper() for item in as_list(filters.get("modalities"))]
        file_types = [item.strip().lower() for item in as_list(filters.get("file_types"))]
        body_part = str(filters.get("body_part") or "").strip().lower()
        participant_id = str(filters.get("participant_id") or "").strip().lower()
        patient_id = str(filters.get("patient_id") or "").strip().lower()
        has_drs_uri = filters.get("has_drs_uri")

        sql = (
            "SELECT * FROM agent_controlled_files WHERE lower(short_title) = ? "
            f"AND lower(dataset_type) IN ({','.join('?' for _ in visible_types)})"
        )
        params: list[Any] = [title]
        params.extend(visible_types)
        if route_systems:
            sql += f" AND lower(COALESCE(route_system, '')) IN ({','.join('?' for _ in route_systems)})"
            params.extend(route_systems)
        if modalities:
            sql += (
                f" AND upper(COALESCE(modality, image_modality, '')) "
                f"IN ({','.join('?' for _ in modalities)})"
            )
            params.extend(modalities)
        if body_part:
            sql += " AND lower(COALESCE(body_part_examined, '')) LIKE ?"
            params.append(f"%{body_part}%")
        if participant_id:
            sql += " AND lower(COALESCE(participant_id, '')) = ?"
            params.append(participant_id)
        if patient_id:
            sql += " AND lower(COALESCE(patient_id, '')) = ?"
            params.append(patient_id)
        if has_drs_uri is not None:
            sql += " AND COALESCE(drs_uri, '') " + ("<> ''" if is_truthy(has_drs_uri) else "= ''")
        from .controlled_transfer import add_transfer_sizes
        with self._connect_controlled() as conn:
            if file_types:
                columns = self._columns(conn, "agent_controlled_files")
                file_type = "file_type, file_format, file_ext" if "file_ext" in columns else "file_type, file_format"
                for value in file_types:
                    sql += f" AND lower(trim(COALESCE({file_type}, ''))) = ?"
                    params.append(value)
            sql += " ORDER BY route_system, participant_id, patient_id, series_instance_uid, file_name LIMIT ?"
            params.append(limit)
            source_rows = [dict(row) for row in conn.execute(sql, params).fetchall()]
            try:
                add_transfer_sizes(conn, source_rows)
            except (sqlite3.Error, ValueError):
                raise ServiceUnavailableError("Controlled transfer-size provenance is unavailable or inconsistent") from None
            rows = [compact_controlled_file(row) for row in source_rows]
        return {
            "short_title": short_title,
            "files": rows,
            "count": len(rows),
            "limit": limit,
            "controlled_access_policy_url": CONTROLLED_ACCESS_POLICY_URL,
            "warning": (
                "These are public metadata rows for controlled-access files. "
                "The MCP server does not grant authorization and must not download controlled data."
            ),
        }

    def find_dicom_annotations(self, **filters: Any) -> dict[str, Any]:
        limit = coerce_limit(filters.get("limit"))
        query = str(filters.get("query") or "").strip().lower()
        modalities = as_list(filters.get("modalities"))
        access_levels = [item.lower() for item in as_list(filters.get("access_levels"))]
        short_titles = [item.lower() for item in as_list(filters.get("short_titles"))]

        sql = (
            "SELECT d.* FROM agent_current_downloads AS d WHERE d.hidden = 0 "
            "AND tcia_has_label(d.file_types, 'DICOM') AND EXISTS ("
            "SELECT 1 FROM agent_dataset_access_summary AS s WHERE s.hidden = 0 "
            "AND lower(s.dataset_type) = lower(d.dataset_type) "
            "AND lower(s.short_title) = lower(d.short_title))"
        )
        params: list[Any] = []
        if short_titles:
            sql += f" AND lower(short_title) IN ({','.join('?' for _ in short_titles)})"
            params.extend(short_titles)
        if access_levels:
            sql += f" AND lower(COALESCE(access_level, '')) IN ({','.join('?' for _ in access_levels)})"
            params.extend(access_levels)
        for modality in modalities:
            sql += " AND tcia_has_label(d.data_types, ?)"
            params.append(modality)
        if query:
            like = f"%{query}%"
            sql += (
                " AND (lower(COALESCE(short_title, '')) LIKE ?"
                " OR lower(COALESCE(title, '')) LIKE ?"
                " OR lower(COALESCE(download_title, '')) LIKE ?"
                " OR lower(COALESCE(description, '')) LIKE ?)"
            )
            params.extend([like] * 4)
        sql += " ORDER BY lower(short_title), download_id, download_title"
        with self._connect_snapshot() as conn:
            rows = [self._compact_download(row) for row in conn.execute(sql, params).fetchall()]
        rows = [row for row in rows if self._download_has_annotation(row)]
        return {
            "downloads": rows[:limit],
            "count": len(rows[:limit]),
            "limit": limit,
            "routing_note": (
                "For open/public DICOM, use IDC/idc-index after TCIA provenance and access are confirmed. "
                "For controlled DICOM, do not generate public IDC/NBIA viewer or download routes."
            ),
            "scope": (
                "TCIA WordPress download-level annotation signals; this operation does not model "
                "DICOM series relationships."
            ),
            "public_dicom_annotation_detail": {
                "SEG": "IDC idc-index seg_index",
                "RTSTRUCT": "IDC idc-index rtstruct_index",
                "ANN": "IDC idc-index ann_index and ann_group_index",
                "SR": "IDC discovery metadata and BigQuery measurement tables",
            },
        }

    def _nifti_dataset_rows(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        if self._object_exists(conn, "agent_nifti_dataset_summary"):
            rows = conn.execute(
                "SELECT * FROM agent_nifti_dataset_summary ORDER BY lower(short_title)"
            ).fetchall()
            output = [dict(row) for row in rows]
        else:
            rows = conn.execute(
                """
                WITH download_summary AS (
                    SELECT parent_source, dataset_type, short_title, MAX(title) AS title,
                           COUNT(*) AS nifti_downloads,
                           group_concat(download_id, '; ') AS download_ids,
                           group_concat(COALESCE(NULLIF(download_title, ''), download_id), '; ') AS download_labels
                    FROM nifti_downloads
                    GROUP BY parent_source, dataset_type, short_title
                ),
                file_summary AS (
                    SELECT short_title,
                           COUNT(*) AS non_dicom_files,
                           SUM(CASE WHEN is_nifti THEN 1 ELSE 0 END) AS nifti_files,
                           SUM(CASE WHEN is_sidecar THEN 1 ELSE 0 END) AS sidecar_files,
                           SUM(CASE WHEN is_package_metadata THEN 1 ELSE 0 END) AS package_metadata_files
                    FROM non_dicom_files
                    GROUP BY short_title
                ),
                radiology_summary AS (
                    SELECT short_title,
                           COUNT(*) AS radiology_series_rows,
                           SUM(CASE WHEN upper(COALESCE(modality, '')) = 'MR' THEN 1 ELSE 0 END) AS mr_files,
                           SUM(CASE WHEN upper(COALESCE(modality, '')) = 'CT' THEN 1 ELSE 0 END) AS ct_files,
                           SUM(CASE WHEN is_derived_object THEN 1 ELSE 0 END) AS derived_radiology_rows,
                           COUNT(DISTINCT NULLIF(subject_id, '')) AS subject_ids,
                           COUNT(DISTINCT NULLIF(study_id, '')) AS study_ids,
                           COUNT(DISTINCT NULLIF(series_id, '')) AS series_ids
                    FROM radiology_series
                    GROUP BY short_title
                ),
                derived_summary AS (
                    SELECT d.short_title,
                           COUNT(*) AS derived_objects,
                           COUNT(DISTINCT dor.derived_object_id) AS linked_derived_objects
                    FROM derived_objects d
                    LEFT JOIN derived_object_references dor
                      ON dor.derived_object_id = d.derived_object_id
                    GROUP BY d.short_title
                )
                SELECT d.*, COALESCE(f.nifti_files, 0) AS nifti_files,
                       COALESCE(f.non_dicom_files, 0) AS non_dicom_files,
                       COALESCE(f.sidecar_files, 0) AS sidecar_files,
                       COALESCE(f.package_metadata_files, 0) AS package_metadata_files,
                       COALESCE(r.radiology_series_rows, 0) AS radiology_series_rows,
                       COALESCE(r.mr_files, 0) AS mr_files,
                       COALESCE(r.ct_files, 0) AS ct_files,
                       COALESCE(r.derived_radiology_rows, 0) AS derived_radiology_rows,
                       COALESCE(x.derived_objects, 0) AS derived_objects,
                       COALESCE(x.linked_derived_objects, 0) AS linked_derived_objects,
                       COALESCE(r.subject_ids, 0) AS subject_ids,
                       COALESCE(r.study_ids, 0) AS study_ids,
                       COALESCE(r.series_ids, 0) AS series_ids
                FROM download_summary d
                LEFT JOIN file_summary f ON lower(f.short_title) = lower(d.short_title)
                LEFT JOIN radiology_summary r ON lower(r.short_title) = lower(d.short_title)
                LEFT JOIN derived_summary x ON lower(x.short_title) = lower(d.short_title)
                ORDER BY lower(d.short_title)
                """
            ).fetchall()
            output = [dict(row) for row in rows]
        package_counts = {
            row["short_title"].lower(): row["rows"]
            for row in conn.execute(
                "SELECT short_title, COUNT(*) AS rows FROM package_files GROUP BY short_title"
            )
        }
        sums_counts = {
            row["short_title"].lower(): row["rows"]
            for row in conn.execute(
                "SELECT short_title, COUNT(*) AS rows FROM aspera_root_sums_inventory GROUP BY short_title"
            )
        }
        for row in output:
            title = str(row.get("short_title") or "").lower()
            row["package_file_rows"] = package_counts.get(title, 0)
            row["aspera_root_sums_rows"] = sums_counts.get(title, 0)
        return output

    def find_nifti_datasets(self, **filters: Any) -> dict[str, Any]:
        limit = coerce_limit(filters.get("limit"))
        short_titles = {item.lower() for item in as_list(filters.get("short_titles"))}
        modalities = {item.upper() for item in as_list(filters.get("modalities"))}
        requires_derived = is_truthy(filters.get("requires_derived_objects"))
        with self._connect_nifti() as conn:
            rows = [compact_nifti_summary(row) for row in self._nifti_dataset_rows(conn)]
        matches: list[dict[str, Any]] = []
        for row in rows:
            title = str(row.get("short_title") or "").lower()
            if short_titles and title not in short_titles:
                continue
            if modalities:
                ok = True
                for modality in modalities:
                    if modality == "MR" and safe_int(row.get("mr_files")) <= 0:
                        ok = False
                    elif modality == "CT" and safe_int(row.get("ct_files")) <= 0:
                        ok = False
                    elif modality not in {"MR", "CT"} and modality.lower() not in str(row).lower():
                        ok = False
                if not ok:
                    continue
            if requires_derived and safe_int(row.get("derived_objects")) <= 0:
                continue
            matches.append(row)
            if len(matches) >= limit:
                break
        return {
            "datasets": matches,
            "count": len(matches),
            "limit": limit,
            "note": "NIfTI metadata is a public, non-controlled optional sidecar. Confirm TCIA provenance and access in the base snapshot first.",
        }

    def get_nifti_files(self, short_title: str, **filters: Any) -> dict[str, Any]:
        title = short_title.strip().lower()
        if not title:
            raise TciaServiceError("short_title is required")
        limit = coerce_limit(filters.get("limit"), default=50, maximum=500)
        modalities = [item.upper() for item in as_list(filters.get("modalities"))]
        subject_id = str(filters.get("subject_id") or "").strip().lower()
        file_name_contains = str(filters.get("file_name_contains") or "").strip().lower()
        derived_only = is_truthy(filters.get("derived_only"))
        has_source_uids = filters.get("has_source_uids")
        with self._connect_nifti() as conn:
            table = "agent_nifti_files" if self._object_exists(conn, "agent_nifti_files") else "radiology_series"
            columns = self._columns(conn, table)
            modality_expr = self._coalesce_expr(columns, ["modality", "Modality"])
            subject_expr = self._coalesce_expr(columns, ["subject_id", "PatientID"])
            series_uid_expr = self._coalesce_expr(columns, ["series_instance_uid", "SeriesInstanceUID"])
            sql = f"SELECT * FROM {table} WHERE lower(short_title) = ?"
            params: list[Any] = [title]
            if modalities:
                sql += f" AND upper({modality_expr}) IN ({','.join('?' for _ in modalities)})"
                params.extend(modalities)
            if subject_id:
                sql += f" AND lower({subject_expr}) = ?"
                params.append(subject_id)
            if file_name_contains:
                sql += " AND lower(COALESCE(file_name, '')) LIKE ?"
                params.append(f"%{file_name_contains}%")
            if derived_only:
                sql += " AND COALESCE(is_derived_object, 0) = 1"
            if has_source_uids is not None:
                if is_truthy(has_source_uids):
                    sql += f" AND {series_uid_expr} <> ''"
                else:
                    sql += f" AND {series_uid_expr} = ''"
            sql += " ORDER BY subject_id, package_path, file_name LIMIT ?"
            params.append(limit)
            rows = [compact_nifti_file(row) for row in conn.execute(sql, params).fetchall()]
        return {"short_title": short_title, "files": rows, "count": len(rows), "limit": limit}

    def get_nifti_derived_objects(self, short_title: str, **filters: Any) -> dict[str, Any]:
        title = short_title.strip().lower()
        if not title:
            raise TciaServiceError("short_title is required")
        limit = coerce_limit(filters.get("limit"), default=50, maximum=500)
        linked_only = is_truthy(filters.get("linked_only"))
        file_name_contains = str(filters.get("file_name_contains") or "").strip().lower()
        confidence = str(filters.get("confidence") or "").strip().lower()
        with self._connect_nifti() as conn:
            if not self._object_exists(conn, "agent_nifti_derived_objects"):
                raise TciaServiceError(
                    "The NIfTI sidecar does not provide agent_nifti_derived_objects. "
                    "The standalone NIfTI artifact is retired; use the unified public non-DICOM V2 tools."
                )
            sql = "SELECT * FROM agent_nifti_derived_objects WHERE lower(short_title) = ?"
            params: list[Any] = [title]
            if linked_only:
                sql += """
                  AND COALESCE(
                    source_nifti_volume_id,
                    source_dicom_series_instance_uid,
                    source_dicom_study_instance_uid,
                    ''
                  ) <> ''
                """
            if confidence:
                sql += " AND lower(COALESCE(confidence, '')) = ?"
                params.append(confidence)
            if file_name_contains:
                sql += " AND lower(COALESCE(file_name, '')) LIKE ?"
                params.append(f"%{file_name_contains}%")
            sql += " ORDER BY file_name, source_nifti_volume_file_name LIMIT ?"
            params.append(limit)
            rows = [compact_nifti_derived(row) for row in conn.execute(sql, params).fetchall()]
        return {
            "short_title": short_title,
            "derived_objects": rows,
            "count": len(rows),
            "limit": limit,
            "note": "Derived-object source links are heuristic unless the inference method records an explicit source identifier.",
        }

    def get_nifti_characteristics(self, short_title: str, **filters: Any) -> dict[str, Any]:
        title = short_title.strip().lower()
        if not title:
            raise TciaServiceError("short_title is required")
        limit = coerce_limit(filters.get("limit"), default=50, maximum=500)
        object_roles = [item.lower() for item in as_list(filters.get("object_roles"))]
        modalities = [
            item.upper() for item in as_list(filters.get("associated_imaging_modalities"))
        ]
        source_access_levels = [
            item.lower() for item in as_list(filters.get("source_access_levels"))
        ]
        subject_id = str(filters.get("subject_id") or "").strip().lower()
        file_name_contains = str(filters.get("file_name_contains") or "").strip().lower()
        has_source_reference = filters.get("has_source_reference")
        with self._connect_nifti() as conn:
            if not self._object_exists(conn, "agent_nifti_characteristics"):
                raise TciaServiceError(
                    "The NIfTI sidecar does not provide agent_nifti_characteristics. "
                    "The standalone NIfTI artifact is retired; use the unified public non-DICOM V2 tools."
                )
            sql = "SELECT * FROM agent_nifti_characteristics WHERE lower(short_title) = ?"
            params: list[Any] = [title]
            if object_roles:
                sql += f" AND lower(object_role) IN ({','.join('?' for _ in object_roles)})"
                params.extend(object_roles)
            if modalities:
                sql += (
                    " AND upper(associated_imaging_modality) IN "
                    f"({','.join('?' for _ in modalities)})"
                )
                params.extend(modalities)
            if source_access_levels:
                sql += (
                    " AND lower(source_access_level) IN "
                    f"({','.join('?' for _ in source_access_levels)})"
                )
                params.extend(source_access_levels)
            if subject_id:
                sql += " AND lower(COALESCE(subject_id, '')) = ?"
                params.append(subject_id)
            if file_name_contains:
                sql += " AND lower(COALESCE(file_name, '')) LIKE ?"
                params.append(f"%{file_name_contains}%")
            if has_source_reference is not None:
                operator = ">" if is_truthy(has_source_reference) else "="
                sql += f" AND COALESCE(source_reference_count, 0) {operator} 0"
            sql += " ORDER BY subject_id, study_id, package_path, file_name LIMIT ?"
            params.append(limit)
            rows = [compact_nifti_characteristic(row) for row in conn.execute(sql, params)]
        return {
            "short_title": short_title,
            "characteristics": rows,
            "count": len(rows),
            "limit": limit,
            "note": (
                "Associated imaging modality describes the image context, not the NIfTI file "
                "format. Source-image access can differ from derived-download access."
            ),
        }

    def find_nifti_review_issues(self, **filters: Any) -> dict[str, Any]:
        limit = coerce_limit(filters.get("limit"), default=50, maximum=500)
        short_titles = [item.lower() for item in as_list(filters.get("short_titles"))]
        statuses = [item.lower() for item in as_list(filters.get("statuses"))]
        severities = [item.lower() for item in as_list(filters.get("severities"))]
        if not statuses:
            statuses = ["manual_review"]
        with self._connect_nifti() as conn:
            if not self._object_exists(conn, "agent_nifti_review_issues"):
                raise TciaServiceError(
                    "The NIfTI sidecar does not provide agent_nifti_review_issues. "
                    "The standalone NIfTI artifact is retired; use the unified public non-DICOM V2 audit tools."
                )
            sql = "SELECT * FROM agent_nifti_review_issues WHERE 1 = 1"
            params: list[Any] = []
            if short_titles:
                sql += f" AND lower(short_title) IN ({','.join('?' for _ in short_titles)})"
                params.extend(short_titles)
            if statuses:
                sql += f" AND lower(status) IN ({','.join('?' for _ in statuses)})"
                params.extend(statuses)
            if severities:
                sql += f" AND lower(severity) IN ({','.join('?' for _ in severities)})"
                params.extend(severities)
            sql += " ORDER BY lower(short_title), issue_code LIMIT ?"
            params.append(limit)
            rows = [compact_nifti_review_issue(row) for row in conn.execute(sql, params)]
        return {"review_issues": rows, "count": len(rows), "limit": limit}

    def get_nifti_package_files(self, short_title: str, **filters: Any) -> dict[str, Any]:
        title = short_title.strip().lower()
        if not title:
            raise TciaServiceError("short_title is required")
        limit = coerce_limit(filters.get("limit"), default=50, maximum=500)
        file_exts = [item.lower().lstrip(".") for item in as_list(filters.get("file_exts"))]
        file_name_contains = str(filters.get("file_name_contains") or "").strip().lower()
        metadata_candidates = filters.get("metadata_candidates")
        with self._connect_nifti() as conn:
            sql = "SELECT * FROM package_files WHERE lower(short_title) = ?"
            params: list[Any] = [title]
            if file_exts:
                sql += f" AND lower(COALESCE(file_ext, '')) IN ({','.join('?' for _ in file_exts)})"
                params.extend(file_exts)
            if file_name_contains:
                sql += " AND lower(COALESCE(file_name, package_path, '')) LIKE ?"
                params.append(f"%{file_name_contains}%")
            if metadata_candidates is not None:
                sql += " AND COALESCE(is_metadata_candidate, 0) = ?"
                params.append(1 if is_truthy(metadata_candidates) else 0)
            sql += " ORDER BY package_path, file_name LIMIT ?"
            params.append(limit)
            rows = [compact_package_file(row) for row in conn.execute(sql, params).fetchall()]
        return {
            "short_title": short_title,
            "package_files": rows,
            "count": len(rows),
            "limit": limit,
            "note": "Aspera package listings are inventory metadata only; browse before downloading large packages.",
        }

    def _pathology_dataset_rows(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        if self._object_exists(conn, "agent_pathology_dataset_summary"):
            return [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM agent_pathology_dataset_summary ORDER BY lower(short_title)"
                )
            ]
        return [
            dict(row)
            for row in conn.execute(
                """
                SELECT s.*,
                       CASE
                         WHEN COALESCE(p.package_file_rows, 0) = 0
                          AND COALESCE(o.file_object_rows, 0) = 0 THEN 'not_imported'
                         WHEN COALESCE(p.package_file_rows, 0) = 0
                          AND COALESCE(o.file_object_rows, 0) > 0 THEN 'pathdb_file_objects_available'
                         WHEN COALESCE(p.package_file_rows, 0) > 0
                          AND COALESCE(o.file_object_rows, 0) = 0 THEN 'package_rows_imported'
                         ELSE 'normalized_file_rows_available'
                       END AS package_inventory_status,
                       COALESCE(p.package_file_rows, 0) AS package_file_rows,
                       COALESCE(o.file_object_rows, 0) AS file_object_rows
                FROM pathology_dataset_summary s
                LEFT JOIN (
                    SELECT short_title, COUNT(*) AS package_file_rows
                    FROM pathology_package_files
                    GROUP BY short_title
                ) p ON lower(p.short_title) = lower(s.short_title)
                LEFT JOIN (
                    SELECT short_title, COUNT(*) AS file_object_rows
                    FROM pathology_file_objects
                    GROUP BY short_title
                ) o ON lower(o.short_title) = lower(s.short_title)
                ORDER BY lower(s.short_title)
                """
            )
        ]

    def find_pathology_datasets(self, **filters: Any) -> dict[str, Any]:
        limit = coerce_limit(filters.get("limit"))
        short_titles = {item.lower() for item in as_list(filters.get("short_titles"))}
        package_inventory_status = str(filters.get("package_inventory_status") or "").strip().lower()
        with_package_inventory = filters.get("with_package_inventory")
        has_pathdb = filters.get("has_pathdb")
        with self._connect_pathology() as conn:
            rows = [compact_pathology_summary(row) for row in self._pathology_dataset_rows(conn)]
        matches: list[dict[str, Any]] = []
        for row in rows:
            title = str(row.get("short_title") or "").lower()
            if short_titles and title not in short_titles:
                continue
            if package_inventory_status and str(row.get("package_inventory_status") or "").lower() != package_inventory_status:
                continue
            if with_package_inventory is not None:
                has_inventory = safe_int(row.get("package_file_rows")) > 0 or safe_int(row.get("file_object_rows")) > 0
                if has_inventory != is_truthy(with_package_inventory):
                    continue
            if has_pathdb is not None:
                pathdb = safe_int(row.get("pathdb_collection_slide_count")) > 0
                if pathdb != is_truthy(has_pathdb):
                    continue
            matches.append(row)
            if len(matches) >= limit:
                break
        return {
            "datasets": matches,
            "count": len(matches),
            "limit": limit,
            "note": "Pathology Aspera packages are the original submitter-provided file copy; PathDB is enrichment/viewer metadata.",
        }

    def get_pathology_downloads(self, **filters: Any) -> dict[str, Any]:
        limit = coerce_limit(filters.get("limit"))
        short_titles = {item.lower() for item in as_list(filters.get("short_titles"))}
        with self._connect_pathology() as conn:
            table = "agent_pathology_downloads" if self._object_exists(conn, "agent_pathology_downloads") else "pathology_downloads"
            sql = f"SELECT * FROM {table} WHERE 1 = 1"
            params: list[Any] = []
            if short_titles:
                sql += f" AND lower(short_title) IN ({','.join('?' for _ in short_titles)})"
                params.extend(short_titles)
            sql += " ORDER BY lower(short_title), download_id LIMIT ?"
            params.append(limit)
            rows = [self._compact_download(row) for row in conn.execute(sql, params).fetchall()]
        return {"downloads": rows, "count": len(rows), "limit": limit}

    def get_pathology_package_files(self, short_title: str, **filters: Any) -> dict[str, Any]:
        title = short_title.strip().lower()
        if not title:
            raise TciaServiceError("short_title is required")
        limit = coerce_limit(filters.get("limit"), default=50, maximum=500)
        file_exts = [item.lower().lstrip(".") for item in as_list(filters.get("file_exts"))]
        file_roles = [item.lower() for item in as_list(filters.get("file_roles"))]
        download_id = str(filters.get("download_id") or "").strip()
        file_name_contains = str(filters.get("file_name_contains") or "").strip().lower()
        with self._connect_pathology() as conn:
            table = "agent_pathology_package_files" if self._object_exists(conn, "agent_pathology_package_files") else "pathology_package_files"
            sql = f"SELECT * FROM {table} WHERE lower(short_title) = ?"
            params: list[Any] = [title]
            if download_id:
                sql += " AND COALESCE(download_id, '') = ?"
                params.append(download_id)
            if file_exts:
                sql += f" AND lower(COALESCE(file_ext, '')) IN ({','.join('?' for _ in file_exts)})"
                params.extend(file_exts)
            if file_roles:
                sql += f" AND lower(COALESCE(file_role, '')) IN ({','.join('?' for _ in file_roles)})"
                params.extend(file_roles)
            if file_name_contains:
                sql += " AND lower(COALESCE(file_name, package_path, '')) LIKE ?"
                params.append(f"%{file_name_contains}%")
            sql += " ORDER BY package_path, file_name LIMIT ?"
            params.append(limit)
            rows = [compact_package_file(row) for row in conn.execute(sql, params).fetchall()]
        return {
            "short_title": short_title,
            "package_files": rows,
            "count": len(rows),
            "limit": limit,
            "note": "These rows are Aspera package inventory metadata, not a download action.",
        }

    def get_pathology_file_objects(self, short_title: str, **filters: Any) -> dict[str, Any]:
        title = short_title.strip().lower()
        if not title:
            raise TciaServiceError("short_title is required")
        limit = coerce_limit(filters.get("limit"), default=50, maximum=500)
        file_exts = [item.lower().lstrip(".") for item in as_list(filters.get("file_exts"))]
        file_roles = [item.lower() for item in as_list(filters.get("file_roles"))]
        file_name_contains = str(filters.get("file_name_contains") or "").strip().lower()
        with self._connect_pathology() as conn:
            table = "agent_pathology_file_objects" if self._object_exists(conn, "agent_pathology_file_objects") else "pathology_file_objects"
            sql = f"SELECT * FROM {table} WHERE lower(short_title) = ?"
            params: list[Any] = [title]
            if file_exts:
                sql += f" AND lower(COALESCE(file_ext, '')) IN ({','.join('?' for _ in file_exts)})"
                params.extend(file_exts)
            if file_roles:
                sql += f" AND lower(COALESCE(file_role, '')) IN ({','.join('?' for _ in file_roles)})"
                params.extend(file_roles)
            if file_name_contains:
                sql += " AND lower(COALESCE(file_name, package_path, '')) LIKE ?"
                params.append(f"%{file_name_contains}%")
            sql += " ORDER BY package_path, file_name LIMIT ?"
            params.append(limit)
            rows = [compact_pathology_file_object(row) for row in conn.execute(sql, params).fetchall()]
        return {"short_title": short_title, "file_objects": rows, "count": len(rows), "limit": limit}

    def get_pathology_disparities(self, **filters: Any) -> dict[str, Any]:
        limit = coerce_limit(filters.get("limit"))
        disparity_types = [item.lower() for item in as_list(filters.get("disparity_types"))]
        short_titles = {item.lower() for item in as_list(filters.get("short_titles"))}
        with self._connect_pathology() as conn:
            sql = "SELECT * FROM pathology_disparities WHERE 1 = 1"
            params: list[Any] = []
            if disparity_types:
                sql += f" AND lower(disparity_type) IN ({','.join('?' for _ in disparity_types)})"
                params.extend(disparity_types)
            if short_titles:
                sql += f" AND lower(COALESCE(short_title, '')) IN ({','.join('?' for _ in short_titles)})"
                params.extend(short_titles)
            sql += " ORDER BY severity, disparity_type, lower(COALESCE(short_title, pathdb_collection, '')) LIMIT ?"
            params.append(limit)
            rows = [normalize_row(row) for row in conn.execute(sql, params).fetchall()]
        return {"disparities": rows, "count": len(rows), "limit": limit}

    def find_clinical_datasets(self, **filters: Any) -> dict[str, Any]:
        limit = coerce_limit(filters.get("limit"))
        visible = self._visible_dataset_keys()
        visible_title_types: dict[str, set[str]] = {}
        for dataset_type, title in visible:
            visible_title_types.setdefault(title, set()).add(dataset_type)
        visible_titles = sorted(
            title for title, dataset_types in visible_title_types.items()
            if len(dataset_types) == 1
        )
        short_titles = [item.lower() for item in as_list(filters.get("short_titles"))]
        source_kinds = [item.lower() for item in as_list(filters.get("source_kinds"))]
        concepts = [item.lower() for item in as_list(filters.get("concepts"))]
        has_conflicts = filters.get("has_conflicts")
        has_clinical_only_subjects = filters.get("has_clinical_only_subjects")
        with self._connect_clinical() as conn:
            sql = "SELECT s.* FROM agent_clinical_dataset_summary AS s WHERE 1 = 1"
            params: list[Any] = []
            sql += f" AND lower(s.short_title) IN ({','.join('?' for _ in visible_titles)})" if visible_titles else " AND 0 = 1"
            params.extend(visible_titles)
            if short_titles:
                sql += f" AND lower(s.short_title) IN ({','.join('?' for _ in short_titles)})"
                params.extend(short_titles)
            for source_kind in source_kinds:
                sql += " AND (',' || lower(s.source_kinds) || ',') LIKE ?"
                params.append(f"%,{source_kind},%")
            for concept in concepts:
                sql += (
                    " AND EXISTS (SELECT 1 FROM agent_clinical_facts AS f "
                    "WHERE lower(f.short_title) = lower(s.short_title) "
                    "AND lower(f.concept) = ?)"
                )
                params.append(concept)
            if has_conflicts is not None:
                sql += " AND s.subjects_with_conflicts " + ("> 0" if is_truthy(has_conflicts) else "= 0")
            if has_clinical_only_subjects is not None:
                sql += " AND s.clinical_only_subjects " + (
                    "> 0" if is_truthy(has_clinical_only_subjects) else "= 0"
                )
            sql += " ORDER BY lower(s.short_title) LIMIT ?"
            params.append(limit)
            rows = [compact_clinical_summary(row) for row in conn.execute(sql, params).fetchall()]
        for row in rows:
            row["dataset_types"] = sorted(
                visible_title_types.get(str(row.get("short_title") or "").casefold(), set())
            )
        return {
            "datasets": rows,
            "count": len(rows),
            "limit": limit,
            "note": "Confirm each dataset in the base TCIA snapshot before using patient-level clinical metadata.",
        }

    def get_clinical_subjects(self, short_title: str, **filters: Any) -> dict[str, Any]:
        title = short_title.strip()
        if not title:
            raise TciaServiceError("short_title is required")
        visible_types = self._require_visible_dataset(short_title)
        if len(visible_types) != 1:
            raise ServiceUnavailableError(
                "Clinical component cannot disambiguate this short_title across dataset types"
            )
        limit = coerce_limit(filters.get("limit"), default=50, maximum=500)
        subject_ids = [item.lower() for item in as_list(filters.get("subject_ids"))]
        include_clinical_only = is_truthy(filters.get("include_clinical_only"))
        has_conflicts = filters.get("has_conflicts")
        include_inferred = filters.get("include_inferred")
        table = "agent_clinical_all_subjects" if include_clinical_only else "agent_clinical_subjects"
        with self._connect_clinical() as conn:
            sql = f"SELECT * FROM {table} WHERE lower(short_title) = lower(?)"
            params: list[Any] = [title]
            if subject_ids:
                sql += f" AND lower(subject_id) IN ({','.join('?' for _ in subject_ids)})"
                params.extend(subject_ids)
            if has_conflicts is not None:
                sql += " AND conflict_count " + ("> 0" if is_truthy(has_conflicts) else "= 0")
            if include_inferred is not None and not is_truthy(include_inferred):
                sql += " AND primary_diagnosis_is_inferred = 0 AND primary_site_is_inferred = 0"
            sql += " ORDER BY lower(subject_id) LIMIT ?"
            params.append(limit)
            rows = [compact_clinical_subject(row) for row in conn.execute(sql, params).fetchall()]
        return {
            "short_title": title,
            "dataset_types": visible_types,
            "subjects": rows,
            "count": len(rows),
            "limit": limit,
            "includes_clinical_only_subjects": include_clinical_only,
            "identity_scope": "Subject identity is scoped by (short_title, subject_id).",
        }

    def get_clinical_facts(self, short_title: str, **filters: Any) -> dict[str, Any]:
        title = short_title.strip()
        if not title:
            raise TciaServiceError("short_title is required")
        visible_types = self._require_visible_dataset(short_title)
        if len(visible_types) != 1:
            raise ServiceUnavailableError(
                "Clinical component cannot disambiguate this short_title across dataset types"
            )
        limit = coerce_limit(filters.get("limit"), default=100, maximum=500)
        subject_id = str(filters.get("subject_id") or "").strip()
        concepts = [item.lower() for item in as_list(filters.get("concepts"))]
        source_kinds = [item.lower() for item in as_list(filters.get("source_kinds"))]
        inferred = filters.get("inferred")
        with self._connect_clinical() as conn:
            sql = "SELECT * FROM agent_clinical_facts WHERE lower(short_title) = lower(?)"
            params: list[Any] = [title]
            if subject_id:
                sql += " AND lower(subject_id) = lower(?)"
                params.append(subject_id)
            if concepts:
                sql += f" AND lower(concept) IN ({','.join('?' for _ in concepts)})"
                params.extend(concepts)
            if source_kinds:
                sql += f" AND lower(source_kind) IN ({','.join('?' for _ in source_kinds)})"
                params.extend(source_kinds)
            if inferred is not None:
                sql += " AND is_inferred = ?"
                params.append(1 if is_truthy(inferred) else 0)
            sql += " ORDER BY lower(subject_id), lower(concept), source_priority DESC LIMIT ?"
            params.append(limit)
            rows = [compact_clinical_fact(row) for row in conn.execute(sql, params).fetchall()]
        return {
            "short_title": title,
            "dataset_types": visible_types,
            "facts": rows,
            "count": len(rows),
            "limit": limit,
            "note": "Lower-priority values remain available for provenance; use resolved subjects for preferred values.",
        }

    def get_clinical_conflicts(self, short_title: str, **filters: Any) -> dict[str, Any]:
        title = short_title.strip()
        if not title:
            raise TciaServiceError("short_title is required")
        visible_types = self._require_visible_dataset(short_title)
        if len(visible_types) != 1:
            raise ServiceUnavailableError(
                "Clinical component cannot disambiguate this short_title across dataset types"
            )
        limit = coerce_limit(filters.get("limit"), default=100, maximum=500)
        subject_id = str(filters.get("subject_id") or "").strip()
        concepts = [item.lower() for item in as_list(filters.get("concepts"))]
        with self._connect_clinical() as conn:
            sql = "SELECT * FROM agent_clinical_conflicts WHERE lower(short_title) = lower(?)"
            params: list[Any] = [title]
            if subject_id:
                sql += " AND lower(subject_id) = lower(?)"
                params.append(subject_id)
            if concepts:
                sql += f" AND lower(concept) IN ({','.join('?' for _ in concepts)})"
                params.extend(concepts)
            sql += " ORDER BY lower(subject_id), lower(concept) LIMIT ?"
            params.append(limit)
            rows = [compact_clinical_conflict(row) for row in conn.execute(sql, params).fetchall()]
        return {
            "short_title": title,
            "dataset_types": visible_types,
            "conflicts": rows,
            "count": len(rows),
            "limit": limit,
            "note": "Review conflicts before analysis; resolved values follow the documented source precedence.",
        }

    def get_participant_summary(
        self, short_titles: list[str] | None = None, dataset_type: str = "both"
    ) -> dict[str, Any]:
        """Count the release's curated index across visible selected datasets."""
        kind = normalize_dataset_type(dataset_type, allow_both=True)
        visible = self._visible_dataset_keys()
        selected = {key for key in visible if kind == "both" or key[0] == kind}
        if short_titles is not None:
            titles = {title.strip().casefold() for title in short_titles}
            if not titles or "" in titles:
                raise InvalidRequestError("short_titles must contain at least one nonempty title")
            if titles - {title for _, title in selected}:
                raise NotFoundError("One or more selected datasets are unavailable")
            selected = {key for key in selected if key[1] in titles}
        manifest, _ = self._installed_contract()
        self._component_identity("participant_inventory.sqlite.gz")
        with self._connect_participants() as conn:
            if not self._object_exists(conn, "agent_participant_group_members"):
                raise ServiceUnavailableError("Curated participant summary requires Participant Inventory schema 10 or later")
            where, params = self._visible_pair_sql(selected, alias="m")
            rows = conn.execute(
                "SELECT subject_category,species,COUNT(*) AS participant_count FROM ("
                "SELECT DISTINCT m.participant_group_id,m.subject_category,m.species "
                "FROM agent_participant_group_members m WHERE " + where +
                ") GROUP BY subject_category,species ORDER BY subject_category,species", params,
            ).fetchall()
            covered = conn.execute(
                "SELECT COUNT(*) FROM (SELECT DISTINCT m.dataset_type,m.short_title "
                "FROM agent_participant_group_members m WHERE " + where + ")", params,
            ).fetchone()[0]
        breakdown = [dict(row) for row in rows]
        totals = {category: sum(row["participant_count"] for row in breakdown
                                if row["subject_category"] == category)
                  for category in ("human", "animal", "phantom", "benchmark", "unclassified")}
        missing = len(selected) - covered
        return {
            "participant_count": sum(totals.values()),
            **{f"{category}_participant_count": count for category, count in totals.items()},
            "dataset_count": len(selected), "datasets_with_participant_inventory": covered,
            "species_breakdown": breakdown,
            "release_fingerprint": manifest["release_fingerprint"],
            "count_basis": "TCIA curated participant index",
            "notices": ([f"Participant inventories are unavailable for {missing} selected datasets."] if missing else []),
        }

    def search_participants(self, **filters: Any) -> dict[str, Any]:
        """Search canonical dataset-scoped participants from the V2 research core."""
        from .participant_clinical import ClinicalParticipantSearch
        dataset_type = normalize_dataset_type(filters.get("dataset_type", "both"), allow_both=True)
        filters = {**filters, "dataset_type": dataset_type}
        clinical = ClinicalParticipantSearch(self, filters)
        limit = coerce_limit(filters.get("limit"), default=25, maximum=500)
        cursor_filters = self._cursor_filters(filters, "participant_inventory.sqlite.gz")
        if clinical.active:
            cursor_filters["_clinical_components"] = clinical.identities
        offset = decode_cursor(filters.get("cursor"), cursor_filters)
        query = str(filters.get("query") or "").strip().lower()
        short_titles = [item.lower() for item in as_list(filters.get("short_titles"))]
        modalities = [item.lower() for item in as_list(filters.get("modalities"))]
        data_categories = [item.lower() for item in as_list(filters.get("data_categories"))]
        data_types = [item.lower() for item in as_list(filters.get("data_types"))]
        file_formats = [item.lower() for item in as_list(filters.get("file_formats"))]
        geometry_statuses = [
            item.lower() for item in as_list(filters.get("geometry_statuses"))
        ]
        access_levels = [item.lower() for item in as_list(filters.get("access_levels"))]
        visible = self._visible_dataset_keys()
        with self._connect_participants() as conn:
            clinical.attach(conn)
            if all(
                self._object_exists(conn, name)
                for name in ("participants", "participant_identifiers", "participant_assets")
            ):
                keys = self._find_participant_keys(
                    conn,
                    query=query,
                    short_titles=short_titles,
                    dataset_type=dataset_type,
                    modalities=modalities,
                    data_categories=data_categories,
                    data_types=data_types,
                    file_formats=file_formats,
                    geometry_statuses=geometry_statuses,
                    access_levels=access_levels,
                    visible_keys=visible,
                    clinical=clinical,
                    limit=limit + 1,
                    offset=offset,
                )
                rows = [
                    normalize_v2_row(row)
                    for row in self._participant_summary_rows(conn, keys)
                ]
                clinical.finish(conn, rows, visible)
                result = page_envelope(
                    "participants", rows, limit=limit, offset=offset,
                    cursor_filters=cursor_filters,
                )
                result.update({
                    "clinical_query": clinical.query,
                    "identity_scope": "Dataset-scoped; Collections and Analysis Results remain distinct.",
                    "public_dicom_detail_route": "IDC/idc-index",
                })
                return result
            sql = clinical.cte + "SELECT * FROM agent_participant_search WHERE " + clinical.predicate("agent_participant_search")
            params: list[Any] = list(clinical.params)
            visible_sql, visible_params = self._visible_pair_sql(visible)
            sql += " AND " + visible_sql
            params.extend(visible_params)
            if query:
                sql += (
                    " AND (lower(short_title) LIKE ? OR lower(display_participant_id) LIKE ? "
                    "OR EXISTS (SELECT 1 FROM agent_participant_identifiers i "
                    "WHERE i.participant_key = agent_participant_search.participant_key "
                    "AND lower(i.raw_identifier) LIKE ?))"
                )
                pattern = f"%{query}%"
                params.extend([pattern, pattern, pattern])
            if short_titles:
                sql += f" AND lower(short_title) IN ({','.join('?' for _ in short_titles)})"
                params.extend(short_titles)
            if dataset_type in {"collection", "analysis result"}:
                sql += " AND lower(dataset_type) = ?"
                params.append(dataset_type)
            if "open" in access_levels and "controlled" not in access_levels:
                sql += " AND has_open_data = 1"
            elif "controlled" in access_levels and "open" not in access_levels:
                sql += " AND has_controlled_data = 1"
            for modality in modalities:
                sql += (
                    " AND instr(',' || lower(replace(replace(COALESCE(modalities, ''), "
                    "';', ','), ' ', '')) || ',', "
                    "',' || replace(replace(?, ';', ','), ' ', '') || ',') > 0"
                )
                params.append(modality)
            search_columns = self._columns(conn, "agent_participant_search")
            for column, values in (
                ("data_categories", data_categories),
                ("data_types", data_types),
                ("file_formats", file_formats),
                ("geometry_statuses", geometry_statuses),
            ):
                if values and column not in search_columns:
                    sql += " AND 0 = 1"
                for value in values if column in search_columns else []:
                    sql += (
                        f" AND instr(',' || lower(replace(replace(COALESCE({column}, ''), "
                        "';', ','), ' ', '')) || ',', "
                        "',' || replace(replace(?, ';', ','), ' ', '') || ',') > 0"
                    )
                    params.append(value)
            sql += (
                " ORDER BY lower(short_title), lower(display_participant_id), participant_key "
                "LIMIT ? OFFSET ?"
            )
            params.extend([limit + 1, offset])
            rows = [normalize_v2_row(row) for row in conn.execute(sql, params).fetchall()]
            clinical.finish(conn, rows, visible)
        result = page_envelope(
            "participants", rows, limit=limit, offset=offset, cursor_filters=cursor_filters
        )
        result.update({
            "clinical_query": clinical.query,
            "identity_scope": "Dataset-scoped; Collections and Analysis Results remain distinct.",
            "public_dicom_detail_route": "IDC/idc-index",
        })
        return result

    def _find_participant_keys(
        self,
        conn: sqlite3.Connection,
        *,
        query: str,
        short_titles: list[str],
        dataset_type: str,
        modalities: list[str],
        data_categories: list[str],
        data_types: list[str],
        file_formats: list[str],
        geometry_statuses: list[str],
        access_levels: list[str],
        visible_keys: set[tuple[str, str]],
        clinical: Any = None,
        limit: int,
        offset: int,
    ) -> list[str]:
        """Find participant keys without expanding the aggregate search view."""
        def select_keys(
            match_sql: str, match_params: list[Any], *, page_offset: int = offset,
            page_limit: int = limit,
        ) -> list[str]:
            params = list(clinical.params if clinical else []) + list(match_params)
            sql = (clinical.cte if clinical else "") + f"SELECT p.participant_key FROM participants p {match_sql} WHERE 1 = 1"
            if clinical:
                sql += " AND " + clinical.predicate("p")
            visible_sql, visible_params = self._visible_pair_sql(visible_keys, alias="p")
            sql += " AND " + visible_sql
            params.extend(visible_params)
            if short_titles:
                sql += (
                    f" AND p.short_title COLLATE NOCASE IN "
                    f"({','.join('?' for _ in short_titles)})"
                )
                params.extend(short_titles)
            if dataset_type in {"collection", "analysis result"}:
                sql += " AND p.dataset_type = ? COLLATE NOCASE"
                params.append(dataset_type)
            asset_columns = self._columns(conn, "participant_assets")
            facet_filters = (
                ("modality", modalities),
                ("data_category", data_categories),
                ("data_type", data_types),
                ("file_format", file_formats),
                ("geometry_status", geometry_statuses),
            )
            restrict_access = (
                "open"
                if "open" in access_levels and "controlled" not in access_levels
                else "controlled"
                if "controlled" in access_levels and "open" not in access_levels
                else ""
            )
            if restrict_access or any(values for _column, values in facet_filters):
                asset_sql = [
                    "EXISTS (SELECT 1 FROM participant_assets a ",
                    "WHERE a.participant_key = p.participant_key",
                ]
                if restrict_access:
                    asset_sql.append(" AND lower(a.access_level) = ?")
                    params.append(restrict_access)
                for column, values in facet_filters:
                    if values and column not in asset_columns:
                        asset_sql.append(" AND 0 = 1")
                    for value in values if column in asset_columns else []:
                        asset_sql.append(
                            f" AND instr(',' || lower(replace(replace(COALESCE(a.{column}, ''), "
                            "';', ','), ' ', '')) || ',', "
                            "',' || replace(replace(?, ';', ','), ' ', '') || ',') > 0"
                        )
                        params.append(value)
                asset_sql.append(")")
                sql += " AND " + "".join(asset_sql)
            sql += (
                " ORDER BY p.short_title COLLATE NOCASE, "
                "p.display_participant_id COLLATE NOCASE, p.participant_key LIMIT ? OFFSET ?"
            )
            params.extend([page_limit, page_offset])
            return [str(row[0]) for row in conn.execute(sql, params)]

        if not query:
            return select_keys("", [])

        exact_match_sql = """
            JOIN (
                SELECT participant_key
                FROM participants
                WHERE short_title = ? COLLATE NOCASE
                   OR display_participant_id = ? COLLATE NOCASE
                UNION
                SELECT participant_key
                FROM participant_identifiers
                WHERE raw_identifier = ? COLLATE NOCASE
                   OR normalized_identifier = ? COLLATE NOCASE
            ) matches USING(participant_key)
        """
        exact_params = [query, query, query, query]
        if select_keys(exact_match_sql, exact_params, page_offset=0, page_limit=1):
            return select_keys(exact_match_sql, exact_params)

        pattern = f"%{query}%"
        substring_match_sql = """
                JOIN (
                    SELECT participant_key
                    FROM participants
                    WHERE short_title LIKE ? COLLATE NOCASE
                       OR display_participant_id LIKE ? COLLATE NOCASE
                    UNION
                    SELECT participant_key
                    FROM participant_identifiers
                    WHERE raw_identifier LIKE ? COLLATE NOCASE
                       OR normalized_identifier LIKE ? COLLATE NOCASE
                ) matches USING(participant_key)
        """
        return select_keys(substring_match_sql, [pattern, pattern, pattern, pattern])

    def _participant_summary_rows(
        self, conn: sqlite3.Connection, participant_keys: list[str]
    ) -> list[sqlite3.Row]:
        """Aggregate only the matched participants, preserving the public view shape."""
        if not participant_keys:
            return []
        values = ",".join(
            f"(?, {ordinal})" for ordinal, _key in enumerate(participant_keys)
        )
        params: list[Any] = list(participant_keys)
        asset_columns = self._columns(conn, "participant_assets")
        data_categories_sql = (
            "group_concat(DISTINCT NULLIF(a.data_category, '')) AS data_categories"
            if "data_category" in asset_columns
            else "NULL AS data_categories"
        )
        data_types_sql = (
            "group_concat(DISTINCT NULLIF(a.data_type, '')) AS data_types"
            if "data_type" in asset_columns
            else "NULL AS data_types"
        )
        geometry_statuses_sql = (
            "group_concat(DISTINCT NULLIF(a.geometry_status, '')) AS geometry_statuses"
            if "geometry_status" in asset_columns
            else "NULL AS geometry_statuses"
        )
        geometry_count_sql = {
            name: (
                f"SUM(COALESCE(a.{name}, 0)) AS {name}"
                if name in asset_columns
                else f"0 AS {name}"
            )
            for name in (
                "geometry_checked_count",
                "geometry_regular_count",
                "geometry_not_regular_count",
                "geometry_not_checked_count",
            )
        }
        sql = f"""
            WITH requested(participant_key, ordinal) AS (VALUES {values}),
            identifier_summary AS (
                SELECT i.participant_key,
                       COUNT(DISTINCT i.identifier_namespace) AS source_namespace_count,
                       group_concat(DISTINCT i.identifier_namespace) AS source_namespaces
                FROM participant_identifiers i
                JOIN requested r USING(participant_key)
                GROUP BY i.participant_key
            ),
            asset_summary AS (
                SELECT a.participant_key,
                       COUNT(DISTINCT a.participant_asset_id) AS inventory_rows,
                       MAX(CASE WHEN a.access_level = 'open' THEN 1 ELSE 0 END) AS has_open_data,
                       MAX(CASE WHEN a.access_level = 'controlled' THEN 1 ELSE 0 END) AS has_controlled_data,
                       MAX(CASE WHEN a.access_level = 'open'
                                     AND instr(upper(COALESCE(a.file_format, '')), 'DICOM') > 0
                                THEN 1 ELSE 0 END) AS has_public_dicom,
                       MAX(CASE WHEN a.source_artifact = 'public_non_dicom_metadata'
                                     AND (COALESCE(a.file_format, '') = ''
                                          OR instr(upper(a.file_format), 'DICOM') = 0
                                          OR instr(upper(a.file_format), 'NIFTI') > 0)
                                THEN 1 ELSE 0 END) AS has_public_non_dicom,
                       MAX(CASE WHEN a.data_domain = 'clinical' THEN 1 ELSE 0 END) AS has_clinical,
                       group_concat(DISTINCT NULLIF(a.data_domain, '')) AS data_domains,
                       {data_categories_sql},
                       {data_types_sql},
                       group_concat(DISTINCT NULLIF(a.modality, '')) AS modalities,
                       group_concat(DISTINCT NULLIF(a.file_format, '')) AS file_formats,
                       {geometry_statuses_sql},
                       {geometry_count_sql['geometry_checked_count']},
                       {geometry_count_sql['geometry_regular_count']},
                       {geometry_count_sql['geometry_not_regular_count']},
                       {geometry_count_sql['geometry_not_checked_count']},
                       group_concat(DISTINCT a.managed_system) AS managed_systems
                FROM participant_assets a
                JOIN requested r USING(participant_key)
                GROUP BY a.participant_key
            )
            SELECT p.*,
                   COALESCE(i.source_namespace_count, 0) AS source_namespace_count,
                   i.source_namespaces,
                   COALESCE(a.inventory_rows, 0) AS inventory_rows,
                   COALESCE(a.has_open_data, 0) AS has_open_data,
                   COALESCE(a.has_controlled_data, 0) AS has_controlled_data,
                   COALESCE(a.has_public_dicom, 0) AS has_public_dicom,
                   COALESCE(a.has_public_non_dicom, 0) AS has_public_non_dicom,
                   COALESCE(a.has_clinical, 0) AS has_clinical,
                   a.data_domains, a.data_categories, a.data_types,
                   a.modalities, a.file_formats, a.geometry_statuses,
                   COALESCE(a.geometry_checked_count, 0) AS geometry_checked_count,
                   COALESCE(a.geometry_regular_count, 0) AS geometry_regular_count,
                   COALESCE(a.geometry_not_regular_count, 0) AS geometry_not_regular_count,
                   COALESCE(a.geometry_not_checked_count, 0) AS geometry_not_checked_count,
                   a.managed_systems
            FROM requested r
            JOIN participants p USING(participant_key)
            LEFT JOIN identifier_summary i USING(participant_key)
            LEFT JOIN asset_summary a USING(participant_key)
            ORDER BY r.ordinal
        """
        return conn.execute(sql, params).fetchall()

    def get_participant(
        self,
        *,
        participant_key: str | None = None,
        short_title: str | None = None,
        participant_id: str | None = None,
        dataset_type: str | None = None,
    ) -> dict[str, Any]:
        """Return one canonical participant plus retained identifier spellings."""
        if not participant_key and not (short_title and participant_id):
            raise TciaServiceError(
                "participant_key or both short_title and participant_id are required"
            )
        kind = normalize_dataset_type(dataset_type) if dataset_type is not None else None
        with self._connect_participants() as conn:
            if participant_key:
                row = conn.execute(
                    "SELECT * FROM agent_participant_search WHERE participant_key = ? "
                    "AND (? IS NULL OR lower(dataset_type) = ?)",
                    (participant_key, kind, kind),
                ).fetchone()
            else:
                rows = conn.execute(
                    """
                    SELECT p.*
                    FROM agent_participant_search p
                    WHERE lower(p.short_title) = lower(?)
                      AND (? IS NULL OR lower(p.dataset_type) = lower(?))
                      AND (lower(p.display_participant_id) = lower(?) OR EXISTS (
                        SELECT 1 FROM agent_participant_identifiers i
                        WHERE i.participant_key = p.participant_key
                          AND lower(i.raw_identifier) = lower(?)
                      ))
                    ORDER BY lower(p.dataset_type)
                    LIMIT 2
                    """,
                    (short_title, kind, kind, participant_id, participant_id),
                ).fetchall()
                if len(rows) > 1:
                    raise TciaServiceError(
                        "Participant identifier is ambiguous across Collection and Analysis Result scope; "
                        "provide dataset_type or participant_key"
                    )
                row = rows[0] if rows else None
            if row is None:
                raise NotFoundError("No participant matched the supplied dataset-scoped identity")
            visible_key = (
                str(row["dataset_type"] or "").strip().casefold(),
                str(row["short_title"] or "").strip().casefold(),
            )
            if visible_key not in self._visible_dataset_keys():
                raise NotFoundError("Participant belongs to a dataset absent from the visible TCIA snapshot")
            key = str(row["participant_key"])
            identifiers = [
                normalize_v2_row(item)
                for item in conn.execute(
                    "SELECT * FROM agent_participant_identifiers "
                    "WHERE participant_key = ? "
                    "AND lower(dataset_type) = lower(?) "
                    "AND lower(short_title) = lower(?) "
                    + " ORDER BY managed_system, identifier_namespace, raw_identifier",
                    [key, row["dataset_type"], row["short_title"]],
                ).fetchall()
            ]
        return {
            "participant": normalize_v2_row(row),
            "identifiers": identifiers,
            "count": 1,
            "identity_scope": "Dataset-scoped; no cross-dataset person identity is asserted.",
        }

    def get_participant_download_plan(self, participant_keys, *, modality, file_format):
        """Resolve a bounded public-image selection using verified TCIA identities.

        IDC series metadata is queried remotely; no images or credentials pass
        through this service. Non-DICOM planning uses TCIA's released metadata.
        """
        from .participant_downloads import plan
        from .models import ParticipantDownloadPlanResponse
        result = plan(self, participant_keys, modality=modality, file_format=file_format)
        from pydantic import ValidationError
        try:
            return ParticipantDownloadPlanResponse.model_validate(result).model_dump(mode="json")
        except ValidationError:
            raise ServiceUnavailableError("Image metadata did not satisfy the shared planning contract") from None

    def get_participant_assets(self, participant_key: str, **filters: Any) -> dict[str, Any]:
        key = participant_key.strip()
        if not key:
            raise InvalidRequestError("participant_key is required")
        limit = coerce_limit(filters.get("limit"), default=100, maximum=500)
        cursor_filters = {
            "participant_key": key,
            **self._cursor_filters(filters, "participant_inventory.sqlite.gz"),
        }
        offset = decode_cursor(filters.get("cursor"), cursor_filters)
        access_levels = [item.lower() for item in as_list(filters.get("access_levels"))]
        data_domains = [item.lower() for item in as_list(filters.get("data_domains"))]
        data_categories = [item.lower() for item in as_list(filters.get("data_categories"))]
        data_types = [item.lower() for item in as_list(filters.get("data_types"))]
        file_formats = [item.lower() for item in as_list(filters.get("file_formats"))]
        geometry_statuses = [
            item.lower() for item in as_list(filters.get("geometry_statuses"))
        ]
        with self._connect_participants() as conn:
            participant = conn.execute(
                "SELECT dataset_type, short_title FROM participants WHERE participant_key = ?",
                (key,),
            ).fetchone()
            if participant is None:
                raise NotFoundError(f"No participant found for participant_key={participant_key!r}")
            if (
                str(participant["dataset_type"] or "").strip().casefold(),
                str(participant["short_title"] or "").strip().casefold(),
            ) not in self._visible_dataset_keys():
                raise NotFoundError("Participant belongs to a dataset absent from the visible TCIA snapshot")
            sql = (
                "SELECT * FROM agent_participant_assets WHERE participant_key = ? "
                "AND lower(dataset_type) = lower(?) AND lower(short_title) = lower(?)"
            )
            params: list[Any] = [key, participant["dataset_type"], participant["short_title"]]
            asset_columns = self._columns(conn, "agent_participant_assets")
            if access_levels:
                sql += f" AND lower(access_level) IN ({','.join('?' for _ in access_levels)})"
                params.extend(access_levels)
            for column, values in (
                ("data_domain", data_domains),
                ("data_category", data_categories),
                ("data_type", data_types),
                ("file_format", file_formats),
                ("geometry_status", geometry_statuses),
            ):
                if values and column not in asset_columns:
                    sql += " AND 0 = 1"
                for value in values if column in asset_columns else []:
                    sql += (
                        f" AND instr(',' || lower(replace(replace(COALESCE({column}, ''), "
                        "';', ','), ' ', '')) || ',', "
                        "',' || replace(replace(?, ';', ','), ' ', '') || ',') > 0"
                    )
                    params.append(value)
            order_column = "data_category" if "data_category" in asset_columns else "data_domain"
            sql += f" ORDER BY {order_column}, managed_system, participant_asset_id LIMIT ? OFFSET ?"
            params.extend([limit + 1, offset])
            rows = [normalize_v2_row(row) for row in conn.execute(sql, params).fetchall()]
        result = page_envelope(
            "assets", rows, limit=limit, offset=offset, cursor_filters=cursor_filters
        )
        result.update({
            "participant_key": key,
            "public_dicom_detail_route": (
                "NBIA" if any(row["managed_system"] == "tcia_nbia" for row in rows)
                else "IDC/idc-index"
            ),
        })
        return result

    def get_dataset_participant_coverage(
        self, short_title: str, dataset_type: str | None = None
    ) -> dict[str, Any]:
        title = short_title.strip()
        if not title:
            raise TciaServiceError("short_title is required")
        kind = normalize_dataset_type(dataset_type) if dataset_type is not None else None
        self._require_visible_dataset(short_title, kind)
        with self._connect_participants() as conn:
            type_sql = " AND lower(dataset_type) = ?" if kind else ""
            type_params: list[Any] = [kind] if kind else []
            participant_count_source = (
                "participants"
                if self._object_exists(conn, "participants")
                else "agent_participant_search"
            )
            participant_count = conn.execute(
                f"SELECT COUNT(*) FROM {participant_count_source} "
                "WHERE lower(short_title) = lower(?)" + type_sql,
                [title, *type_params],
            ).fetchone()[0]
            unlinked = [
                normalize_v2_row(row)
                for row in conn.execute(
                    "SELECT * FROM agent_dataset_assets_without_participant_crosswalk "
                    "WHERE lower(short_title) = lower(?)" + type_sql + " ORDER BY data_domain",
                    [title, *type_params],
                ).fetchall()
            ]
            issues = [
                normalize_v2_row(row)
                for row in conn.execute(
                    "SELECT * FROM agent_participant_link_issues "
                    "WHERE lower(short_title) = lower(?)" + type_sql + " ORDER BY status, issue_code",
                    [title, *type_params],
                ).fetchall()
            ]
            self._add_issue_dispositions(conn, issues)
            sources = [
                {
                    key: value
                    for key, value in normalize_v2_row(row).items()
                    if key != "source_path"
                }
                for row in conn.execute(
                    "SELECT * FROM participant_inventory_sources ORDER BY source_name"
                ).fetchall()
            ]
        return {
            "short_title": title,
            "dataset_type": dataset_type,
            "participant_count": participant_count,
            "unlinked_dataset_assets": unlinked,
            "participant_link_issues": issues,
            "sources": sources,
            "coverage_complete": not unlinked and not any(
                str(issue.get("status") or "").lower() not in {"resolved", "closed"}
                for issue in issues
            ),
        }

    def _add_issue_dispositions(self, conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> None:
        if not self._object_exists(conn, "participant_issue_dispositions"):
            return
        for row in rows:
            disposition = conn.execute(
                "SELECT disposition,evidence_reference FROM participant_issue_dispositions WHERE issue_id=?",
                (row.get("issue_id"),),
            ).fetchone()
            if disposition:
                row["current_disposition"] = disposition[0]
                row["disposition_evidence_reference"] = disposition[1]

    def find_participant_link_issues(self, **filters: Any) -> dict[str, Any]:
        limit = coerce_limit(filters.get("limit"), default=50, maximum=500)
        short_titles = [item.lower() for item in as_list(filters.get("short_titles"))]
        statuses = [item.lower() for item in as_list(filters.get("statuses"))]
        visible = self._visible_dataset_keys()
        with self._connect_participants() as conn:
            sql = "SELECT * FROM agent_participant_link_issues WHERE 1 = 1"
            params: list[Any] = []
            visible_sql, visible_params = self._visible_pair_sql(visible)
            sql += " AND " + visible_sql
            params.extend(visible_params)
            if short_titles:
                sql += f" AND lower(short_title) IN ({','.join('?' for _ in short_titles)})"
                params.extend(short_titles)
            if statuses:
                sql += f" AND lower(status) IN ({','.join('?' for _ in statuses)})"
                params.extend(statuses)
            sql += " ORDER BY lower(short_title), status, issue_code LIMIT ?"
            params.append(limit)
            rows = [normalize_v2_row(row) for row in conn.execute(sql, params).fetchall()]
            self._add_issue_dispositions(conn, rows)
        return {"participant_link_issues": rows, "count": len(rows), "limit": limit}

    def resolve_file_dois(self, locators: list[dict[str, Any]]) -> dict[str, Any]:
        from .file_dois import resolve
        return resolve(self, locators)

    def find_public_non_dicom_assets(self, **filters: Any) -> dict[str, Any]:
        """Query V2 public non-DICOM detail; public DICOM remains an IDC concern."""
        limit = coerce_limit(filters.get("limit"), default=50, maximum=500)
        cursor_filters = self._cursor_filters(filters, "public_non_dicom_metadata.sqlite.gz")
        offset = decode_cursor(filters.get("cursor"), cursor_filters)
        short_titles = [item.lower() for item in as_list(filters.get("short_titles"))]
        participant_id = str(filters.get("participant_id") or "").strip().lower()
        file_formats = [item.lower() for item in as_list(filters.get("file_formats"))]
        media_kinds = [item.lower() for item in as_list(filters.get("media_kinds"))]
        object_roles = [item.lower() for item in as_list(filters.get("object_roles"))]
        modalities = [item.lower() for item in as_list(filters.get("modalities"))]
        geometry_statuses = [
            item.lower() for item in as_list(filters.get("geometry_statuses"))
        ]
        requires_annotations = is_truthy(filters.get("requires_annotations"))
        visible = self._visible_dataset_keys()
        with self._connect_public_non_dicom() as conn:
            sql = "SELECT * FROM agent_public_non_dicom_assets a WHERE 1 = 1"
            params: list[Any] = []
            visible_sql, visible_params = self._visible_pair_sql(visible, alias="a")
            sql += " AND " + visible_sql
            params.extend(visible_params)
            asset_columns = self._columns(conn, "agent_public_non_dicom_assets")
            if short_titles:
                sql += f" AND lower(a.short_title) IN ({','.join('?' for _ in short_titles)})"
                params.extend(short_titles)
            if participant_id:
                sql += (
                    " AND EXISTS (SELECT 1 FROM agent_public_non_dicom_asset_participants p "
                    "WHERE p.asset_id = a.asset_id AND lower(p.subject_id) = ?)"
                )
                params.append(participant_id)
            for column, values in (
                ("file_format", file_formats),
                ("modality", modalities),
                ("media_kind", media_kinds),
                ("object_role", object_roles),
                ("geometry_status", geometry_statuses),
            ):
                if values and column not in asset_columns:
                    sql += " AND 0 = 1"
                elif values:
                    sql += f" AND lower(COALESCE(a.{column}, '')) IN ({','.join('?' for _ in values)})"
                    params.extend(values)
            if requires_annotations:
                annotation_roles = sorted(NON_DICOM_ANNOTATION_ROLES)
                sql += (
                    " AND lower(COALESCE(a.object_role, '')) IN "
                    f"({','.join('?' for _ in annotation_roles)})"
                )
                params.extend(annotation_roles)
            sql += " ORDER BY lower(a.short_title), a.asset_id LIMIT ? OFFSET ?"
            params.extend([limit + 1, offset])
            rows = [public_asset_download(row) for row in conn.execute(sql, params).fetchall()]
        result = page_envelope(
            "assets", rows, limit=limit, offset=offset, cursor_filters=cursor_filters
        )
        result.update({
            "scope": "Public non-DICOM and narrowly reviewed IDC-missing DICOM exceptions.",
            "public_dicom_detail_route": "IDC/idc-index",
            "annotation_roles": sorted(NON_DICOM_ANNOTATION_ROLES),
            "annotation_relationship_scope": (
                "Annotation and segmentation assets are discoverable by object_role. This endpoint "
                "does not infer or expose source-to-annotation relationships."
            ),
        })
        return result

    def _download_has_annotation(self, row: dict[str, Any]) -> bool:
        labels = json_text_values(row, ["download_types", "data_types", "file_types"])
        if self._labels_have_annotation(labels):
            return True
        free_text = " | ".join(
            str(row.get(name) or "") for name in ("download_title", "description")
        )
        return ANNOTATION_FREE_TEXT_PATTERN.search(free_text) is not None

    def _labels_have_annotation(self, labels: list[str]) -> bool:
        normalized = {
            re.sub(r"[^a-z0-9]+", " ", str(label).casefold()).strip()
            for label in labels
            if str(label).strip()
        }
        return bool(normalized & ANNOTATION_LABELS)

    def _label_matches(self, labels: list[str], requested: str) -> bool:
        needle = re.sub(r"[^a-z0-9]+", " ", requested.casefold()).strip()
        return any(
            needle == re.sub(r"[^a-z0-9]+", " ", str(label).casefold()).strip()
            for label in labels
        )
