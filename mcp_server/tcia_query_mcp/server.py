"""MCP adapter for the TCIA query service.

This layer is intentionally thin: it exposes hand-authored, read-only MCP tools
over :mod:`tcia_query_mcp.service` and keeps the TCIA snapshot/query logic out
of the protocol adapter.
"""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.routing import Route

from . import __version__
from .models import (
    FileLocator,
    FileDOIsResponse,
    AccessSummaryResponse,
    AssetsResponse,
    BundleResponse,
    ClinicalConflictsResponse,
    ClinicalDatasetsResponse,
    ClinicalFactsResponse,
    ClinicalSubjectsResponse,
    ControlledDatasetsResponse,
    ControlledFilesResponse,
    DataCiteDetailResponse,
    DataCiteSearchResponse,
    DatasetDetailResponse,
    DatasetTypeFilter,
    DatasetImpactResponse,
    DatasetSearchResponse,
    DatasetVersionsResponse,
    DicomAnnotationsResponse,
    DownloadsResponse,
    DownloadPlanResponse,
    ParticipantDownloadPlanResponse,
    LinkIssuesResponse,
    ParticipantDetailResponse,
    ParticipantsResponse,
    ParticipantSummaryResponse,
    CoverageResponse,
    V1ReleasesResponse,
    VerifiedPublicationsResponse,
    SingleDatasetTypeFilter,
)
from .service import CONTROLLED_ACCESS_POLICY_URL, TciaQueryService, TciaServiceError


SERVER_NAME = "tcia-query-mcp"
SERVER_TITLE = "TCIA Query MCP"

INSTRUCTIONS = """Read-only, snapshot-local TCIA metadata. Start with
get_snapshot_info. Use search tools for compact discovery and follow with detail
tools. Results cover TCIA-published Collections and Analysis Results.
Check download-level access and format labels before routing: public DICOM detail
belongs to IDC/idc-index; controlled metadata never grants access. Preserve
dataset-scoped participant identity. Use get_participant_summary for curated
counts; reserve identity diagnostics for troubleshooting and honor summary notices.
This server never transfers payload data."""

GUIDE = f"""\
# Querying TCIA With This MCP Server

TCIA provenance comes from WordPress Collection and Analysis Result
records in the base snapshot. Downstream resources such as IDC, CDA, General
Commons, CTDC, PathDB, DataCite, and Aspera enrich or route access; they do not
decide whether something is TCIA-published.

Recommended workflow:

1. Call `get_snapshot_info` and confirm the V2 bundle fingerprint, research
   core, and any needed optional detail artifact.
2. Use `search_datasets` for broad discovery. Use `get_dataset` for one short
   title, including current downloads and related Analysis Results.
3. Use `get_download_plan` for dataset download requirements. For images from an
   existing cohort, use `get_participant_download_plan`; review coverage, unresolved
   routes and provider versions. It can read external IDC metadata and never
   transfers images or credentials.
   Use `summarize_access` for the dataset access overview. Creative Commons is
   open access, Creative Commons NonCommercial is open with a noncommercial
   restriction, and controlled/restricted licenses require the TCIA policy:
   {CONTROLLED_ACCESS_POLICY_URL}
4. For advanced public DICOM exploration or viewers, use IDC after TCIA
   provenance and access are confirmed. Do not generate public viewer/download
   routes for controlled-access data.
5. Use `get_dataset_versions` and `get_dataset_v1_releases` for release-history
   questions when the loaded base snapshot includes those views.
6. Use `search_datacite_dois` and `get_datacite_doi` for DOI metadata and
   citation-ready output. DataCite event metrics are not TCIA download totals.
7. Use `search_verified_publications` and `get_dataset_impact` for verified
   analytical use. TCIA's maintained EndNote library means the linked dataset
   was analyzed in the listed publication.
8. Use `get_participant_summary` for archive or selected-dataset counts. Report
   the curated count and relevant species; reserve identity diagnostics for
   troubleshooting or methodology questions. Surface returned coverage notices.
   Use `search_participants`, `get_participant`, and `get_participant_assets`
   for dataset-scoped participant discovery and holdings. Use
   `get_dataset_participant_coverage` before asserting complete linkage.
9. Use `get_controlled_access_files` only for public file-grain metadata about
   controlled-access records. It does not grant authorization.
10. Use the clinical tools for patient-level resolved values, sourced facts, and
   conflicts. Subject identity is scoped by `(short_title, subject_id)`; retain
   source provenance and distinguish dataset-scope inferred values.
11. Use `resolve_file_dois` for exact file-locator to dataset DOI matching before
    citation formatting. It is snapshot-local, never fetches input URLs, and
    reports ambiguous, unmatched, and unavailable mappings explicitly.
12. Use `find_public_non_dicom_assets` for V2 NIfTI, pathology, and other
   non-DICOM detail. Retired standalone NIfTI/pathology tools cannot be enabled
   on the public MCP server.
"""

PUBLIC_V2_TOOL_NAMES = (
    "get_snapshot_info",
    "get_participant_summary",
    "search_participants",
    "get_participant",
    "get_participant_assets",
    "get_dataset_participant_coverage",
    "find_participant_link_issues",
    "resolve_file_dois",
    "find_public_non_dicom_assets",
    "search_datasets",
    "get_dataset",
    "search_datacite_dois",
    "get_datacite_doi",
    "search_verified_publications",
    "get_dataset_impact",
    "get_dataset_versions",
    "get_dataset_v1_releases",
    "get_current_downloads",
    "get_download_plan",
    "get_participant_download_plan",
    "summarize_access",
    "find_controlled_access_datasets",
    "get_controlled_access_files",
    "find_dicom_annotations",
    "find_clinical_datasets",
    "get_clinical_subjects",
    "get_clinical_facts",
    "get_clinical_conflicts",
)

LEGACY_MCP_TOOL_NAMES = (
    "find_nifti_datasets",
    "get_nifti_files",
    "get_nifti_derived_objects",
    "get_nifti_characteristics",
    "find_nifti_review_issues",
    "get_nifti_package_files",
    "find_pathology_datasets",
    "get_pathology_downloads",
    "get_pathology_package_files",
    "get_pathology_file_objects",
    "get_pathology_disparities",
)


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


def _csv_env(name: str) -> list[str]:
    return [item.strip() for item in os.environ.get(name, "").split(",") if item.strip()]


def _transport_security() -> TransportSecuritySettings:
    """Configure FastMCP host/origin protection for hosted HTTP deployments."""

    if _env_bool("TCIA_MCP_DNS_REBINDING_PROTECTION", default=False):
        return TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=_csv_env("TCIA_MCP_ALLOWED_HOSTS") or ["127.0.0.1", "localhost"],
            allowed_origins=_csv_env("TCIA_MCP_ALLOWED_ORIGINS")
            or ["http://127.0.0.1", "http://localhost"],
        )
    return TransportSecuritySettings(enable_dns_rebinding_protection=False)


mcp = MCPServer(
    "TCIA Query",
    title=SERVER_TITLE,
    version=__version__,
    instructions=INSTRUCTIONS,
)

QUERY_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)

_service: TciaQueryService | None = None


def configure_service(
    *,
    snapshot_db: str | os.PathLike[str] | None = None,
    controlled_db: str | os.PathLike[str] | None = None,
    nifti_db: str | os.PathLike[str] | None = None,
    pathology_db: str | os.PathLike[str] | None = None,
    clinical_db: str | os.PathLike[str] | None = None,
    participant_db: str | os.PathLike[str] | None = None,
    public_non_dicom_db: str | os.PathLike[str] | None = None,
    bundle_manifest: str | os.PathLike[str] | None = None,
    skill_root: str | os.PathLike[str] | None = None,
) -> TciaQueryService:
    """Replace the process-wide service used by MCP tools."""

    global _service
    _service = TciaQueryService(
        snapshot_db=snapshot_db,
        controlled_db=controlled_db,
        nifti_db=nifti_db,
        pathology_db=pathology_db,
        clinical_db=clinical_db,
        participant_db=participant_db,
        public_non_dicom_db=public_non_dicom_db,
        bundle_manifest=bundle_manifest,
        skill_root=skill_root,
    )
    return _service


def service() -> TciaQueryService:
    global _service
    if _service is None:
        _service = TciaQueryService()
    return _service


def guard(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Convert expected service exceptions into clean MCP tool errors."""

    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except TciaServiceError as exc:
            action = (
                "retry after installing/checking the required V2 artifact"
                if exc.retryable
                else "correct the input and retry"
            )
            raise ToolError(f"{exc.code}: {exc}. Action: {action}.") from None

    return wrapper


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def get_snapshot_info() -> BundleResponse:
    """Return the installed V2 manifest, profile, component schemas, and capabilities."""

    return service().bundle_info()


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def get_participant_summary(
    short_titles: list[str] | None = None, dataset_type: DatasetTypeFilter = "both"
) -> ParticipantSummaryResponse:
    """Return curated participant totals for the archive or selected datasets, with species counts."""
    return service().get_participant_summary(short_titles=short_titles, dataset_type=dataset_type)


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def search_participants(
    query: str | None = None,
    diagnosis: str | None = None,
    primary_site: str | None = None,
    include_inferred: bool = True,
    short_titles: list[str] | None = None,
    dataset_type: DatasetTypeFilter = "both",
    access_levels: list[str] | None = None,
    data_categories: list[str] | None = None,
    data_types: list[str] | None = None,
    file_formats: list[str] | None = None,
    geometry_statuses: list[str] | None = None,
    modalities: list[str] | None = None,
    cursor: str | None = None,
    limit: int = 25,
) -> ParticipantsResponse:
    """Search participant imaging availability AND clinical diagnosis/primary-site text.

    Clinical text uses literal case-insensitive substrings within the same Collection
    subject. include_inferred=False requires patient-level evidence and recorded
    selected values; default True allows inferred labels. Filters apply before
    paging. Clinical matches retain values, inference flags and evidence scope.
    Missing clinical metadata is an error. This tool never downloads images."""
    return service().search_participants(
        query=query,
        diagnosis=diagnosis,
        primary_site=primary_site,
        include_inferred=include_inferred,
        short_titles=short_titles,
        dataset_type=dataset_type,
        access_levels=access_levels,
        data_categories=data_categories,
        data_types=data_types,
        file_formats=file_formats,
        geometry_statuses=geometry_statuses,
        modalities=modalities,
        cursor=cursor,
        limit=limit,
    )


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def get_participant(
    participant_key: str | None = None,
    short_title: str | None = None,
    participant_id: str | None = None,
    dataset_type: SingleDatasetTypeFilter | None = None,
) -> ParticipantDetailResponse:
    """Return one canonical participant and every retained source identifier spelling."""
    return service().get_participant(
        participant_key=participant_key,
        short_title=short_title,
        participant_id=participant_id,
        dataset_type=dataset_type,
    )


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def get_participant_assets(
    participant_key: str,
    access_levels: list[str] | None = None,
    data_categories: list[str] | None = None,
    data_types: list[str] | None = None,
    file_formats: list[str] | None = None,
    geometry_statuses: list[str] | None = None,
    data_domains: list[str] | None = None,
    cursor: str | None = None,
    limit: int = 100,
) -> AssetsResponse:
    """Return participant holdings with public facets and geometry assessment summaries."""
    return service().get_participant_assets(
        participant_key,
        access_levels=access_levels,
        data_categories=data_categories,
        data_types=data_types,
        file_formats=file_formats,
        geometry_statuses=geometry_statuses,
        data_domains=data_domains,
        cursor=cursor,
        limit=limit,
    )


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def get_dataset_participant_coverage(
    short_title: str, dataset_type: SingleDatasetTypeFilter | None = None
) -> CoverageResponse:
    """Report participant counts, unlinked assets, source coverage, and link issues."""
    return service().get_dataset_participant_coverage(short_title, dataset_type=dataset_type)


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def find_participant_link_issues(
    short_titles: list[str] | None = None,
    statuses: list[str] | None = None,
    limit: int = 50,
) -> LinkIssuesResponse:
    """Find explicit V2 participant linkage and crosswalk review states."""
    return service().find_participant_link_issues(
        short_titles=short_titles, statuses=statuses, limit=limit
    )


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def resolve_file_dois(locators: list[FileLocator]) -> FileDOIsResponse:
    """Resolve 1–200 exact DRS URIs, file IDs, controlled series UIDs or public PathDB file URLs to dataset DOIs. Never fetches URLs or transfers files."""
    return service().resolve_file_dois([item.model_dump() for item in locators])


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def find_public_non_dicom_assets(
    short_titles: list[str] | None = None,
    participant_id: str | None = None,
    file_formats: list[str] | None = None,
    modalities: list[str] | None = None,
    geometry_statuses: list[str] | None = None,
    media_kinds: list[str] | None = None,
    object_roles: list[str] | None = None,
    requires_annotations: bool = False,
    cursor: str | None = None,
    limit: int = 50,
) -> AssetsResponse:
    """Query V2 public non-DICOM files by format, modality, geometry, or technical role."""
    return service().find_public_non_dicom_assets(
        short_titles=short_titles,
        participant_id=participant_id,
        file_formats=file_formats,
        modalities=modalities,
        geometry_statuses=geometry_statuses,
        media_kinds=media_kinds,
        object_roles=object_roles,
        requires_annotations=requires_annotations,
        cursor=cursor,
        limit=limit,
    )


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def search_datasets(
    query: str | None = None,
    short_titles: list[str] | None = None,
    dataset_type: DatasetTypeFilter = "both",
    access_levels: list[str] | None = None,
    modalities: list[str] | None = None,
    data_types: list[str] | None = None,
    download_types: list[str] | None = None,
    file_types: list[str] | None = None,
    cancer_types: list[str] | None = None,
    cancer_locations: list[str] | None = None,
    species: list[str] | None = None,
    programs: list[str] | None = None,
    external_resources: list[str] | None = None,
    has_external_clinical_resource: bool | None = None,
    doi: str | None = None,
    cursor: str | None = None,
    limit: int = 25,
) -> DatasetSearchResponse:
    """Search TCIA-published Collections and Analysis Results.

    Use this for TCIA provenance and discovery. Filter by download-level modality/file labels
    when the user asks about data formats, and by top-level external_resources when the user asks
    about curated external Clinical, Genomics, Proteomics, Software, or Image Analyses resources.
    """

    return service().search_datasets(
        query=query,
        short_titles=short_titles,
        dataset_type=dataset_type,
        access_levels=access_levels,
        modalities=modalities,
        data_types=data_types,
        download_types=download_types,
        file_types=file_types,
        cancer_types=cancer_types,
        cancer_locations=cancer_locations,
        species=species,
        programs=programs,
        external_resources=external_resources,
        has_external_clinical_resource=has_external_clinical_resource,
        doi=doi,
        cursor=cursor,
        limit=limit,
    )


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def get_dataset(short_title: str) -> DatasetDetailResponse:
    """Return one TCIA dataset by short title, including access, current downloads, and related results."""

    return service().get_dataset(short_title=short_title)


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def search_datacite_dois(
    query: str | None = None,
    dois: list[str] | None = None,
    short_titles: list[str] | None = None,
    sort_by: str = "doi",
    cursor: str | None = None,
    limit: int = 25,
) -> DataCiteSearchResponse:
    """Search TCIA DataCite DOI metadata and source-specific event metrics."""
    return service().search_datacite_dois(
        query=query,
        dois=dois,
        short_titles=short_titles,
        sort_by=sort_by,
        cursor=cursor,
        limit=limit,
    )


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def get_datacite_doi(doi: str, citation_style: str = "apa") -> DataCiteDetailResponse:
    """Return complete basic DataCite metadata plus a citation in the requested style."""
    return service().get_datacite_doi(doi=doi, citation_style=citation_style)


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def search_verified_publications(
    query: str | None = None,
    dataset_dois: list[str] | None = None,
    short_titles: list[str] | None = None,
    from_year: int | None = None,
    to_year: int | None = None,
    cursor: str | None = None,
    limit: int = 25,
) -> VerifiedPublicationsResponse:
    """Search TCIA's EndNote-backed records of verified dataset analytical use."""
    return service().search_verified_publications(
        query=query,
        dataset_dois=dataset_dois,
        short_titles=short_titles,
        from_year=from_year,
        to_year=to_year,
        cursor=cursor,
        limit=limit,
    )


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def get_dataset_impact(short_title: str, publication_limit: int = 25) -> DatasetImpactResponse:
    """Combine DataCite event metrics with EndNote-verified analytical publications."""
    return service().get_dataset_impact(
        short_title=short_title, publication_limit=publication_limit
    )


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def get_dataset_versions(short_title: str, limit: int = 100) -> DatasetVersionsResponse:
    """Return WordPress version-history rows matched to one TCIA dataset short title."""

    return service().get_dataset_versions(
        short_title=short_title,
        limit=limit,
    )


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def get_dataset_v1_releases(
    short_titles: list[str] | None = None,
    dataset_type: DatasetTypeFilter = "both",
    released_since: str | None = None,
    released_before: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
) -> V1ReleasesResponse:
    """Return best-available first-release dates from agent_dataset_v1_releases."""

    return service().get_dataset_v1_releases(
        short_titles=short_titles,
        dataset_type=dataset_type,
        released_since=released_since,
        released_before=released_before,
        cursor=cursor,
        limit=limit,
    )


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def get_current_downloads(
    short_title: str,
    access_levels: list[str] | None = None,
    modalities: list[str] | None = None,
    data_types: list[str] | None = None,
    download_types: list[str] | None = None,
    file_types: list[str] | None = None,
    requires_annotations: bool = False,
    cursor: str | None = None,
    limit: int = 25,
) -> DownloadsResponse:
    """Return current WordPress download rows for one dataset.

    Use this before download advice because TCIA modality, file type, and access labels live at
    download level and mixed datasets can contain both open and controlled files.
    """

    return service().get_current_downloads(
        short_title=short_title,
        access_levels=access_levels,
        modalities=modalities,
        data_types=data_types,
        download_types=download_types,
        file_types=file_types,
        requires_annotations=requires_annotations,
        cursor=cursor,
        limit=limit,
    )


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def get_download_plan(
    short_title: str,
    dataset_type: SingleDatasetTypeFilter | None = None,
    download_ids: list[str] | None = None,
    access_levels: list[str] | None = None,
) -> DownloadPlanResponse:
    """Plan selected dataset downloads with software help and access requirements.

    This is metadata only. Show the referenced software instructions; do not infer
    authorization or installed-tool readiness. Unknown/conflicting routes need review.
    """
    return service().get_download_plan(
        short_title,
        dataset_type=dataset_type,
        download_ids=download_ids,
        access_levels=access_levels,
    )


@mcp.tool(
    annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True),
    meta={"snapshot_local": False, "external_metadata": "IDC REST for public DICOM; no payload transfers"},
    structured_output=True,
)
@guard
def get_participant_download_plan(
    participant_keys: list[str], modality: str, file_format: Literal["DICOM", "non-DICOM"],
) -> ParticipantDownloadPlanResponse:
    """Plan exact public images for up to 100 TCIA participant keys.

    Validate TCIA participant identity first. DICOM metadata comes from IDC's
    versioned REST service; non-DICOM metadata comes from the installed TCIA
    inventory. Show coverage and unresolved items. This does not download data,
    handle credentials, infer segmentation relationships, or grant controlled access.
    """
    return service().get_participant_download_plan(
        participant_keys, modality=modality, file_format=file_format,
    )


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def summarize_access(
    short_title: str, dataset_type: SingleDatasetTypeFilter | None = None
) -> AccessSummaryResponse:
    """Summarize the access routes for one dataset. Specify dataset_type for shared short titles."""

    return service().summarize_access(short_title=short_title, dataset_type=dataset_type)


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def find_controlled_access_datasets(
    modalities: list[str] | None = None,
    file_types: list[str] | None = None,
    requires_annotations: bool = False,
    include_mixed: bool = True,
    limit: int = 25,
) -> ControlledDatasetsResponse:
    """Find controlled or mixed-access TCIA datasets from the base WordPress snapshot."""

    return service().find_controlled_access_datasets(
        modalities=modalities,
        file_types=file_types,
        requires_annotations=requires_annotations,
        include_mixed=include_mixed,
        limit=limit,
    )


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def get_controlled_access_files(
    short_title: str,
    route_systems: list[str] | None = None,
    modalities: list[str] | None = None,
    file_types: list[str] | None = None,
    body_part: str | None = None,
    participant_id: str | None = None,
    patient_id: str | None = None,
    has_drs_uri: bool | None = None,
    limit: int = 50,
) -> ControlledFilesResponse:
    """Query public file-grain metadata for controlled-access downloads.

    file_size_bytes is reported inventory/series metadata, not necessarily ZIP payload bytes.
    Use nullable download_size_bytes for exact payload assertions; download_size_label can be rounded.
    This returns metadata only. It does not grant authorization or retrieve controlled files.
    """

    return service().get_controlled_access_files(
        short_title=short_title,
        route_systems=route_systems,
        modalities=modalities,
        file_types=file_types,
        body_part=body_part,
        participant_id=participant_id,
        patient_id=patient_id,
        has_drs_uri=has_drs_uri,
        limit=limit,
    )


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def find_dicom_annotations(
    query: str | None = None,
    short_titles: list[str] | None = None,
    modalities: list[str] | None = None,
    access_levels: list[str] | None = None,
    limit: int = 25,
) -> DicomAnnotationsResponse:
    """Find TCIA DICOM annotation download signals; use IDC for series relationships."""

    return service().find_dicom_annotations(
        query=query,
        short_titles=short_titles,
        modalities=modalities,
        access_levels=access_levels,
        limit=limit,
    )


@guard
def find_nifti_datasets(
    short_titles: list[str] | None = None,
    modalities: list[str] | None = None,
    requires_derived_objects: bool = False,
    limit: int = 25,
) -> dict[str, Any]:
    """Summarize datasets represented in the optional public NIfTI SQLite sidecar."""

    return service().find_nifti_datasets(
        short_titles=short_titles,
        modalities=modalities,
        requires_derived_objects=requires_derived_objects,
        limit=limit,
    )


@guard
def get_nifti_files(
    short_title: str,
    modalities: list[str] | None = None,
    subject_id: str | None = None,
    file_name_contains: str | None = None,
    derived_only: bool = False,
    has_source_uids: bool | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Return public NIfTI radiology file/series rows from the optional NIfTI sidecar."""

    return service().get_nifti_files(
        short_title=short_title,
        modalities=modalities,
        subject_id=subject_id,
        file_name_contains=file_name_contains,
        derived_only=derived_only,
        has_source_uids=has_source_uids,
        limit=limit,
    )


@guard
def get_nifti_derived_objects(
    short_title: str,
    linked_only: bool = False,
    file_name_contains: str | None = None,
    confidence: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Return probable NIfTI segmentation/derived objects and source-image references."""

    return service().get_nifti_derived_objects(
        short_title=short_title,
        linked_only=linked_only,
        file_name_contains=file_name_contains,
        confidence=confidence,
        limit=limit,
    )


@guard
def get_nifti_characteristics(
    short_title: str,
    object_roles: list[str] | None = None,
    associated_imaging_modalities: list[str] | None = None,
    source_access_levels: list[str] | None = None,
    subject_id: str | None = None,
    file_name_contains: str | None = None,
    has_source_reference: bool | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Return reviewed NIfTI object roles, imaging context, and source relationships."""

    return service().get_nifti_characteristics(
        short_title=short_title,
        object_roles=object_roles,
        associated_imaging_modalities=associated_imaging_modalities,
        source_access_levels=source_access_levels,
        subject_id=subject_id,
        file_name_contains=file_name_contains,
        has_source_reference=has_source_reference,
        limit=limit,
    )


@guard
def find_nifti_review_issues(
    short_titles: list[str] | None = None,
    statuses: list[str] | None = None,
    severities: list[str] | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Find dataset-level NIfTI QC questions; defaults to open manual-review items."""

    return service().find_nifti_review_issues(
        short_titles=short_titles,
        statuses=statuses,
        severities=severities,
        limit=limit,
    )


@guard
def get_nifti_package_files(
    short_title: str,
    file_exts: list[str] | None = None,
    file_name_contains: str | None = None,
    metadata_candidates: bool | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Return NIfTI Aspera package file inventory rows from the optional NIfTI sidecar."""

    return service().get_nifti_package_files(
        short_title=short_title,
        file_exts=file_exts,
        file_name_contains=file_name_contains,
        metadata_candidates=metadata_candidates,
        limit=limit,
    )


@guard
def find_pathology_datasets(
    short_titles: list[str] | None = None,
    package_inventory_status: str | None = None,
    with_package_inventory: bool | None = None,
    has_pathdb: bool | None = None,
    limit: int = 25,
) -> dict[str, Any]:
    """Summarize datasets in the optional pathology/Aspera SQLite sidecar."""

    return service().find_pathology_datasets(
        short_titles=short_titles,
        package_inventory_status=package_inventory_status,
        with_package_inventory=with_package_inventory,
        has_pathdb=has_pathdb,
        limit=limit,
    )


@guard
def get_pathology_downloads(short_titles: list[str] | None = None, limit: int = 25) -> dict[str, Any]:
    """Return pathology Aspera download scope rows from the optional pathology sidecar."""

    return service().get_pathology_downloads(short_titles=short_titles, limit=limit)


@guard
def get_pathology_package_files(
    short_title: str,
    file_exts: list[str] | None = None,
    file_roles: list[str] | None = None,
    download_id: str | None = None,
    file_name_contains: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Return pathology Aspera package inventory rows for one TCIA dataset."""

    return service().get_pathology_package_files(
        short_title=short_title,
        file_exts=file_exts,
        file_roles=file_roles,
        download_id=download_id,
        file_name_contains=file_name_contains,
        limit=limit,
    )


@guard
def get_pathology_file_objects(
    short_title: str,
    file_exts: list[str] | None = None,
    file_roles: list[str] | None = None,
    file_name_contains: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Return normalized pathology file objects from PathDB/package-derived metadata."""

    return service().get_pathology_file_objects(
        short_title=short_title,
        file_exts=file_exts,
        file_roles=file_roles,
        file_name_contains=file_name_contains,
        limit=limit,
    )


@guard
def get_pathology_disparities(
    short_titles: list[str] | None = None,
    disparity_types: list[str] | None = None,
    limit: int = 25,
) -> dict[str, Any]:
    """Return PathDB/package/download scope disparity rows from the optional pathology sidecar."""

    return service().get_pathology_disparities(
        short_titles=short_titles,
        disparity_types=disparity_types,
        limit=limit,
    )


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def find_clinical_datasets(
    short_titles: list[str] | None = None,
    source_kinds: list[str] | None = None,
    concepts: list[str] | None = None,
    has_conflicts: bool | None = None,
    has_clinical_only_subjects: bool | None = None,
    limit: int = 25,
) -> ClinicalDatasetsResponse:
    """Summarize dataset coverage in the optional patient-level clinical SQLite sidecar."""

    return service().find_clinical_datasets(
        short_titles=short_titles,
        source_kinds=source_kinds,
        concepts=concepts,
        has_conflicts=has_conflicts,
        has_clinical_only_subjects=has_clinical_only_subjects,
        limit=limit,
    )


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def get_clinical_subjects(
    short_title: str,
    subject_ids: list[str] | None = None,
    include_clinical_only: bool = False,
    has_conflicts: bool | None = None,
    include_inferred: bool = True,
    limit: int = 50,
) -> ClinicalSubjectsResponse:
    """Return resolved patient-level clinical rows for one TCIA dataset.

    By default, only image-linked subjects are returned. Dataset-scope inferred diagnosis/site
    values are included but explicitly flagged; set include_inferred false to exclude those rows.
    """

    return service().get_clinical_subjects(
        short_title=short_title,
        subject_ids=subject_ids,
        include_clinical_only=include_clinical_only,
        has_conflicts=has_conflicts,
        include_inferred=include_inferred,
        limit=limit,
    )


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def get_clinical_facts(
    short_title: str,
    subject_id: str | None = None,
    concepts: list[str] | None = None,
    source_kinds: list[str] | None = None,
    inferred: bool | None = None,
    limit: int = 100,
) -> ClinicalFactsResponse:
    """Return long-form clinical facts with source priority, provenance, and inference flags."""

    return service().get_clinical_facts(
        short_title=short_title,
        subject_id=subject_id,
        concepts=concepts,
        source_kinds=source_kinds,
        inferred=inferred,
        limit=limit,
    )


@mcp.tool(annotations=QUERY_ANNOTATIONS, meta={"snapshot_local": True}, structured_output=True)
@guard
def get_clinical_conflicts(
    short_title: str,
    subject_id: str | None = None,
    concepts: list[str] | None = None,
    limit: int = 100,
) -> ClinicalConflictsResponse:
    """Return patient/concept disagreements retained by the clinical sidecar."""

    return service().get_clinical_conflicts(
        short_title=short_title,
        subject_id=subject_id,
        concepts=concepts,
        limit=limit,
    )


@mcp.resource("tcia://guide", mime_type="text/markdown")
def guide_resource() -> str:
    """How to query TCIA with these tools."""

    return GUIDE


@mcp.resource("tcia://snapshot/info", mime_type="application/json")
def snapshot_info_resource() -> str:
    """Installed V2 manifest, profile, component schemas, and capabilities."""

    return json.dumps(service().bundle_info(), indent=2, sort_keys=True)


def http_app(server: MCPServer | None = None, *, host: str = "127.0.0.1"):
    """Return the dual-era Starlette app for MCP streamable HTTP transport."""

    server = server or mcp
    configured = "/mcp"
    app = server.streamable_http_app(
        streamable_http_path=configured,
        stateless_http=True,
        json_response=True,
        transport_security=_transport_security(),
        host=host,
    )
    base = configured.rstrip("/")
    spellings = [base, f"{base}/"] if base else ["/"]
    found = {r.path: r for r in app.router.routes if isinstance(r, Route) and r.path in spellings}
    if found:
        endpoint = next(iter(found.values())).endpoint
        for path in spellings:
            if path not in found:
                app.router.routes.append(Route(path, endpoint=endpoint, name="mcp_alt_path"))
        app.router.redirect_slashes = False
    return app


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the TCIA query MCP server.")
    parser.add_argument("--snapshot-db", help="Path to tcia_snapshot.sqlite.")
    parser.add_argument("--controlled-db", help="Path to controlled_access_metadata.sqlite.")
    parser.add_argument("--nifti-db", help="Path to nifti_metadata.sqlite.")
    parser.add_argument("--pathology-db", help="Path to pathology_metadata.sqlite.")
    parser.add_argument("--clinical-db", help="Path to clinical_metadata.sqlite.")
    parser.add_argument("--participant-db", help="Path to participant_inventory.sqlite.")
    parser.add_argument("--public-non-dicom-db", help="Path to public_non_dicom_metadata.sqlite.")
    parser.add_argument("--bundle-manifest", help="Path to tcia_metadata_v2_bundle_manifest.json.")
    parser.add_argument("--skill-root", type=Path, help="Skill repository root.")
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument("--http", action="store_true", help="Alias for --transport http.")
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind host.")
    parser.add_argument("--port", type=int, default=8765, help="HTTP bind port.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    configure_service(
        snapshot_db=args.snapshot_db,
        controlled_db=args.controlled_db,
        nifti_db=args.nifti_db,
        pathology_db=args.pathology_db,
        clinical_db=args.clinical_db,
        participant_db=args.participant_db,
        public_non_dicom_db=args.public_non_dicom_db,
        bundle_manifest=args.bundle_manifest,
        skill_root=args.skill_root,
    )
    transport = "http" if args.http else args.transport
    if transport == "stdio":
        mcp.run(transport="stdio")
        return 0

    import uvicorn

    uvicorn.run(http_app(host=args.host), host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
